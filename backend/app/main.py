import os,json,asyncio,hashlib,re,zipfile,io,mimetypes,sqlite3,secrets
from datetime import datetime,timedelta,timezone
from pathlib import Path
from contextlib import asynccontextmanager
from fastapi import FastAPI,Request,HTTPException,UploadFile,File,Form,Query
from fastapi.responses import FileResponse,JSONResponse,StreamingResponse
from fastapi.staticfiles import StaticFiles
from .http_io import run as run_http_io
from . import db,security,parsers,rules,documents,provider,tasks,reviews,exports,material_quality
from .config import ROOT,DATA,PORT,APP_VERSION,MAX_FILE
from . import material_summary
from . import model_routing
from . import deepseek_pool
from . import deepseek_profiles
from .api.v2 import install as install_api_v2
from .resource_contracts import FilePatch, PagePatch, FactPatch, MentorCreate, MentorPatch, FindingPatch, AnalysisRequest

@asynccontextmanager
async def lifespan(app):
    db.init()
    from .runtime_identity import loaded
    loaded('server')
    # Front-load the lazy tokenizer outside the first author's submission transaction.
    try:
        await asyncio.to_thread(parsers.tokens,'写作')
    except Exception:
        import logging
        logging.getLogger(__name__).warning('Tokenizer warm-up unavailable')
    from .delivery_release import recover_interrupted
    recover_interrupted()
    session_directory=Path(os.environ.get('PAPER_SESSION_DIR',str(ROOT/'.runtime')))
    session_directory.mkdir(parents=True,exist_ok=True)
    (session_directory/f'session-{PORT}.json').write_text(db.dumps({'port':PORT,'bootstrap_token':security.BOOTSTRAP_TOKEN,'pid':os.getpid(),'data_directory':str(DATA)}),encoding='utf-8')
    try:
        yield
    finally:
        from .read_cache import cache
        from .transport_pool import process_clients
        process_clients.close()
        cache.close()

app=FastAPI(title='砚台 · 论文工作台',version=APP_VERSION,lifespan=lifespan)
from .api.routers import mount as mount_api_routers
mount_api_routers(app)
from pydantic import ValidationError
@app.exception_handler(ValidationError)
async def writing_contract_error(request,error):
    return JSONResponse({'detail':{'code':'INVALID_CONTRACT','message':'输入或阶段产物不符合约定结构','fields':[{'location':list(x['loc']),'message':x['msg'],'type':x['type']} for x in error.errors(include_input=False)]}},422)
@app.middleware('http')
async def boundary(request,call_next):
    host=request.headers.get('host','').split(':')[0]
    configured_hosts={value.strip() for value in os.environ.get('PAPER_ALLOWED_HOSTS','').split(',') if value.strip()} if os.environ.get('PAPER_CONTAINER_DEPLOYMENT')=='1' else set()
    if host not in {'127.0.0.1','localhost','testserver',*configured_hosts}: return JSONResponse({'detail':'本地服务不接受此Host'},403)
    origin=request.headers.get('origin')
    configured_origins={value.strip() for value in os.environ.get('PAPER_ALLOWED_ORIGINS','').split(',') if value.strip()} if os.environ.get('PAPER_CONTAINER_DEPLOYMENT')=='1' else set()
    if origin and origin not in {f'http://127.0.0.1:{PORT}',f'http://localhost:{PORT}','http://127.0.0.1:5173','http://localhost:5173','http://testserver',*configured_origins}: return JSONResponse({'detail':'不允许的请求来源'},403)
    public=request.url.path in ('/api/v1/health','/api/v1/session','/api/v1/studio/zotero/callback','/api/v2/studio/zotero/callback','/api/v1/mcp/oauth/callback','/api/v2/mcp/oauth/callback')
    if request.url.path.startswith('/api/') and not public:
        if not secrets.compare_digest(request.cookies.get('paper_session',''),security.SESSION_TOKEN): return JSONResponse({'detail':'请通过启动器打开本机工作台'},401)
        if request.method not in ('GET','HEAD','OPTIONS') and not secrets.compare_digest(request.headers.get('x-csrf-token',''),security.SESSION_TOKEN): return JSONResponse({'detail':'会话校验失败'},403)
    response=await call_next(request)
    if response.headers.get('content-type','').startswith('text/html'):
        response.headers['Cache-Control']='no-store'
    if request.url.path.startswith('/assets/') and re.search(r'-[A-Za-z0-9_-]{8,}\.(?:js|css|woff2?)$',request.url.path):
        response.headers['Cache-Control']='public, max-age=31536000, immutable'
    response.headers['X-Content-Type-Options']='nosniff';response.headers['Referrer-Policy']='same-origin';response.headers['X-Frame-Options']='SAMEORIGIN'
    return response
@app.exception_handler(ValueError)
async def value_error(req,e): return JSONResponse({'detail':security.redact(e)},422)
@app.exception_handler(provider.ProviderError)
async def upstream_error(req,e): return JSONResponse({'detail':security.redact(e),'outcome_unknown':e.unknown},502)
@app.get('/api/v1/health')
def health():
    from .runtime_identity import loaded
    identity=loaded('server')
    return {'status':'ok','version':APP_VERSION,'key_configured':security.key_status()['configured'],
            'build_id':identity['build_id'],'loaded_at':identity['loaded_at'],
            'capabilities':identity['capabilities'],'health_scope':'http_liveness'}
@app.get('/api/v1/runtime/read-cache')
def read_cache_status():
    from .read_cache import cache
    return cache.status()
@app.post('/api/v1/session')
def session(body:dict,request:Request):
    token=body.get('token','')
    if token and secrets.compare_digest(token,security.BOOTSTRAP_TOKEN):
        response=JSONResponse({'csrf':security.SESSION_TOKEN});response.set_cookie('paper_session',security.SESSION_TOKEN,httponly=True,samesite='strict',max_age=86400);return response
    if secrets.compare_digest(request.cookies.get('paper_session',''),security.SESSION_TOKEN): return {'csrf':security.SESSION_TOKEN}
    raise HTTPException(401,'请运行启动脚本，通过带会话的本机链接进入')
def body_project(pid): return security.require_project(pid)
def file_record(fid):
    f=db.one('SELECT * FROM files WHERE id=?',(fid,))
    if not f: raise HTTPException(404,'文件不存在')
    return f
@app.get('/api/v1/projects')
def projects(include_archived:bool=False): return db.rows('SELECT * FROM projects'+('' if include_archived else ' WHERE archived=0')+' ORDER BY archived,updated_at DESC')
@app.post('/api/v1/projects')
def create_project(body:dict):
    from .input_validation import project_fields
    values=project_fields(body,create=True)
    pid=db.uid();stamp=db.now();db.execute('INSERT INTO projects(id,title,paper_type,brief,target_words,budget,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)',(pid,values['title'],values['paper_type'],db.dumps(values['brief']),values['target_words'],values['budget'],stamp,stamp));db.set_setting('paper_plan_required:'+pid,True);return body_project(pid)
@app.get('/api/v1/projects/{pid}')
def project(pid):
    p=body_project(pid);p['brief']=db.loads(p['brief'],{});p['stats']={name:db.one(f'SELECT COUNT(*) AS n FROM {table} WHERE project_id=?',(pid,))['n'] for name,table in [('files','files'),('rules','rules'),('sections','sections'),('facts','facts'),('references','bibliography')]};p['word_count']=sum(documents.counts(r['text'])['total'] for r in db.rows('SELECT r.text FROM sections s JOIN revisions r ON r.id=s.current_revision_id WHERE s.project_id=?',(pid,)));p['findings']=db.rows('SELECT * FROM findings WHERE project_id=? ORDER BY created_at DESC LIMIT 12',(pid,));p['cost']=db.one('SELECT COALESCE(SUM(cost),0) AS known_cost,SUM(CASE WHEN cost IS NULL AND status=\'completed\' THEN 1 ELSE 0 END) AS unknown_calls FROM generation_runs WHERE project_id=?',(pid,))
    return p
@app.patch('/api/v1/projects/{pid}')
@db.atomic
def patch_project(pid,body:dict):
    from .input_validation import project_fields
    values=project_fields(body)
    old=body_project(pid)
    if old.get('current_budget_revision_id') and values.get('target_words',old['target_words'])!=old['target_words']:raise HTTPException(409,'请通过篇幅预算修改总目标')
    db.execute('INSERT INTO project_revisions VALUES(?,?,?,?,?)',(db.uid(),pid,'project',db.dumps(old),db.now()))
    for key,value in values.items():
        val=db.dumps(value) if key=='brief' else value
        db.execute(f'UPDATE projects SET {key}=?,updated_at=? WHERE id=?',(val,db.now(),pid))
    if 'brief' in body: documents.fact_changed(pid,'brief')
    return project(pid)
@app.get('/api/v1/projects/{pid}/expense-budget')
def project_budget(pid):
    body_project(pid)
    from .summary_billing import budget
    return budget(pid)
@app.get('/api/v1/projects/{pid}/files')
def files(pid,include_summary_state:bool=True):
    body_project(pid)
    summary_states={r['file_id']:r for r in material_summary.batch_status(pid)['files']} if include_summary_state else {}
    return [{**f,'parse_quality':material_quality.summary(f),'summary_state':summary_states.get(f['id'],{}).get('state','not_started' if include_summary_state else 'loading')} for f in db.rows('SELECT * FROM files WHERE project_id=? ORDER BY created_at DESC',(pid,))]
@app.get('/api/v1/material-summary/settings')
def summary_settings():return material_summary.settings()
@app.put('/api/v1/material-summary/settings')
def save_summary_settings(body:dict):return material_summary.save_settings(body)
@app.post('/api/v1/material-summary/models')
def summary_models():return material_summary.models()
@app.get('/api/v1/files/{fid}/summary')
def material_summary_status(fid):return material_summary.status(fid)
@app.post('/api/v1/files/{fid}/summary')
def summarize_material(fid):return material_summary.enqueue(fid)
@app.get('/api/v1/projects/{pid}/materials/summary-status')
def material_summary_batch_status(pid):return material_summary.batch_status(pid)
@app.post('/api/v1/projects/{pid}/materials/summary-billing')
def reconcile_summary_billing(pid):
    from .summary_billing import reconcile
    body_project(pid);return reconcile(pid)
@app.post('/api/v1/projects/{pid}/tasks/billing-reconcile')
def reconcile_task_billing(pid,body:dict):
    from .summary_billing import reconcile,budget
    body_project(pid);profile=body.get('profile')
    if profile is not None:
        if profile not in ('material-summary','gpt-fallback','primary','image-generation'):raise HTTPException(422,'账单核对接口类型无效')
        return reconcile(pid,profile=profile)
    # Query configured routes. A failed query must not
    # turn into a success toast or release any unresolved request reservation.
    results=[]
    for route in ('primary','material-summary','gpt-fallback','image-generation'):
        if route=='image-generation':
            from .image_generation import ready as image_ready
            if not image_ready():continue
        if route=='gpt-fallback' and not model_routing.ready():continue
        if route=='material-summary' and not security.key_status(route)['configured']:continue
        if route=='primary' and not security.key_status()['configured']:continue
        try:results.append({'profile':route,**reconcile(pid,profile=route)})
        except (ValueError,provider.ProviderError,HTTPException) as error:
            results.append({'profile':route,'reconciled':False,'reason':security.redact(error)})
    return {'profiles':results,'budget':budget(pid),
            'message':None if results else '未找到已配置的账单查询接口，费用预留保持不变。'}
@app.post('/api/v1/projects/{pid}/materials/resume-summaries')
def resume_summary_tasks(pid):return material_summary.resume_budget(pid)
@app.get('/api/v1/files/{fid}/summary/markdown')
def material_summary_markdown(fid):
    from fastapi.responses import Response
    from urllib.parse import quote
    state=material_summary.status(fid);summary=state['summary'];f=file_record(fid)
    if not summary:
        recovered=state.get('source_point_recovery') or {}
        if not recovered.get('points') and not recovered.get('original_guidance_clues'):raise HTTPException(404,'尚无已保存的总结')
        summary={'overview':'尚未生成综合总结；以下是当前原文的待分类线索与已定位的历史片段。','key_points':[],'topics':[],'model':'本地原文回查，无新增模型请求'}
    lines=['# '+f['name'],'','## 整体概括','',summary['overview'],'','## 核心要点','']
    if state.get('stale'):lines[2:2]=['> 此总结已过期：原文、资料用途或读取规则已变化，尚未按当前资料重新整理。','']
    def point(p):
        text=p['text']+'（第 '+ '、'.join(str(n) for n in p['pages'])+' 页）'
        if p.get('evidence_status')=='needs_review' or p.get('claim_review_required'):text+='【要点与原文依据待核对】'
        if p.get('historical_source'):text+='【相同原件历史来源：'+p['historical_source']['file_name']+'；采用结论未转移】'
        if p.get('quote'):text+='\n\n> '+p['quote'].replace('\n','\n> ')+'\n'
        return text
    lines.extend('- '+point(p) for p in summary['key_points']);lines.extend(['','## 主题归纳',''])
    for topic in summary['topics']:
        lines.extend(['### '+topic['title'],'']);lines.extend('- '+point(p) for p in topic['points']);lines.append('')
    recovery=state.get('source_point_recovery') or {}
    if recovery.get('points'):
        lines.extend(['','## 历史分段原文回查','按当前原文定位历史引句，综合总结与语义仍需核对。',''])
        lines.extend('- '+point(p) for p in recovery['points'])
    if recovery.get('original_guidance_clues'):
        lines.extend(['','## 原文规范线索，待分类','完整原文仅作候选线索，核对用途与条件后再采用。',''])
        lines.extend('- 第 '+str(c['pages'][0])+' 页\n\n> '+c['quote'].replace('\n','\n> ') for c in recovery['original_guidance_clues'])
    if summary.get('source_points'):
        lines.extend(['','## 全部分段要点与原文',''])
        lines.extend('- '+point(p) for p in summary['source_points'])
    if summary.get('source_review_gaps'):
        lines.extend(['','## 片段中仍待核对的依据',''])
        lines.extend('- '+gap['text']+'：'+gap['reason'] for gap in summary['source_review_gaps'])
    lines.extend(['模型：'+summary['model'],'AI 整理结果需对照原文核对；引句定位不代表要点已获得语义支持。'])
    if summary.get('source_review'):lines.extend(['','来源：Codex 结合原文与已保存分段复核整理；未创建新的远端生成请求。'])
    if summary.get('excluded_pages'):
        lines.extend(['','未纳入正文归纳：'])
        lines.extend('- 第 '+str(p['page'])+' 页：'+p['reason'] for p in summary['excluded_pages'])
    return Response('\n'.join(lines),media_type='text/markdown; charset=utf-8',headers={'Content-Disposition':"attachment; filename*=UTF-8''"+quote(f['name']+'-总结.md')})
@app.post('/api/v1/projects/{pid}/materials/summarize')
def summarize_materials(pid):
    return material_summary.enqueue_batch(pid)
@app.post('/api/v1/projects/{pid}/materials/repair')
def repair_materials(pid):
    body_project(pid);queued=[]
    for f in db.rows('SELECT * FROM files WHERE project_id=? AND active=1 ORDER BY created_at',(pid,)):
        if material_quality.summary(f)['repair_needed']:
            queued.append(tasks.enqueue(pid,'parse',{'file_id':f['id'],'repair':True})['id'])
    return {'task_ids':queued,'count':len(queued),'external_requests':False,'message':'本地补解析已排队；保留来源编号，结果仍需人工核对'}
@app.post('/api/v1/files/{fid}/reparse')
def reparse_file(fid):
    f=file_record(fid)
    return tasks.enqueue(f['project_id'],'parse',{'file_id':fid,'repair':True})
@app.get('/api/v1/files/{fid}/parse-report')
def parse_report(fid):
    f=file_record(fid);return material_quality.summary(f,include_pages=True)
@app.post('/api/v1/projects/{pid}/files')
def upload(pid:str,file:UploadFile=File(...),role:str=Form('research'),egress:str=Form('selected_content'),advanced_parsing:bool=Form(False)):
    body_project(pid)
    if advanced_parsing:
        from .parsing_service import validate_original
        validate_original({'extension':Path(file.filename or '').suffix.lower()})
    data=file.file.read(MAX_FILE+1);f,new=parsers.register_file(pid,file.filename or 'file.txt',data,role,egress)
    task=tasks.enqueue(pid,'parse',{'file_id':f['id'],**({'advanced_parsing':True} if advanced_parsing else {})}) if advanced_parsing or new or f['status']!='ready' or material_quality.summary(f)['repair_needed'] else None
    return {'file':f,'task':task}
@app.post('/api/v1/projects/{pid}/imports/local')
def import_local(pid,body:dict):
    body_project(pid);source=(ROOT.parent/'格式').resolve()
    if not source.is_dir(): raise HTTPException(404,'未找到工作目录旁的“格式”文件夹，请上传资料')
    result=[]
    for path in sorted(source.iterdir()):
        if path.is_file() and path.suffix.lower() in parsers.SUPPORTED:
            role='rules' if path.suffix.lower()=='.pptx' or '说明' in path.name else 'example'
            f,new=parsers.register_file(pid,path.name,path.read_bytes(),role,'selected_content')
            task=tasks.enqueue(pid,'parse',{'file_id':f['id']}) if new or f['status']!='ready' or material_quality.summary(f)['repair_needed'] else None;result.append({'file_id':f['id'],'name':path.name,'new':new,'task_id':task['id'] if task else None})
    return {'files':result}
@app.patch('/api/v1/files/{fid}')
def patch_file(fid,body:FilePatch):
    from .resource_mutations import patch_file as update
    return update(fid,body.model_dump(exclude_unset=True))
@app.get('/api/v1/files/{fid}/download')
def download_file(fid):
    f=file_record(fid)
    from .literature_library import authorize_original_download
    f=authorize_original_download(f['project_id'],fid)
    return FileResponse(security.safe_object(f['sha256']),filename=f['name'])
@app.get('/api/v1/files/{fid}/pages')
def pages(fid):
    f=file_record(fid);quality=material_quality.summary(f,include_pages=True)
    states={p['id']:p for p in quality['page_states']}
    rows=db.rows('SELECT * FROM pages WHERE file_id=? ORDER BY page_number',(fid,))
    from .content_view import page_views
    views=page_views(f,rows) if f['active'] else {}
    return [{**p,**views.get(p['page_number'],{}),'extraction':states.get(p['id'],{})} for p in rows]
@app.post('/api/v1/files/{fid}/review')
def review_document(fid,body:dict):
    from .material_review import review_file
    result=review_file(fid,body)
    from .content_view import record_current_review
    result['current_reviewed_pages']=record_current_review(fid,body.get('expected_text_hashes'))
    return {**result,'pages':pages(fid),'parse_report':material_quality.summary(file_record(fid),include_pages=True)}
@app.get('/api/v1/projects/{pid}/materials/review')
def project_material_review_state(pid):
    from .material_review import project_state
    return project_state(pid)
@app.post('/api/v1/projects/{pid}/materials/review')
def review_all_materials(pid,body:dict):
    from .material_review import review_project as confirm_originals
    return confirm_originals(pid,body)
@app.get('/api/v1/pages/{page_id}')
def page_detail(page_id):
    p=db.one('SELECT p.*,f.project_id,f.name,f.extension FROM pages p JOIN files f ON f.id=p.file_id WHERE p.id=?',(page_id,))
    if not p: raise HTTPException(404,'页面不存在')
    p['images']=db.loads(p['images'],[]);p['sources']=db.rows('SELECT * FROM sources WHERE page_id=?',(page_id,));p['extraction']=next((x for x in material_quality.summary(file_record(p['file_id']),True)['page_states'] if x['id']==page_id),{});
    from .content_view import page_views
    original=file_record(p['file_id'])
    if original['active']:p.update(page_views(original,db.rows('SELECT * FROM pages WHERE file_id=? ORDER BY page_number',(p['file_id'],))).get(p['page_number'],{}))
    return p
@app.patch('/api/v1/pages/{page_id}')
def review_page(page_id,body:PagePatch):
    from .resource_mutations import review_page as update
    values=body.model_dump(exclude_unset=True)
    expected=values.pop('expected_text_hash',None)
    update(page_id,values)
    if values.get('review_state')=='reviewed' and expected:
        from .content_view import record_current_review
        page=db.one('SELECT file_id FROM pages WHERE id=?',(page_id,));record_current_review(page['file_id'],{page_id:expected})
    return page_detail(page_id)
@app.post('/api/v1/pages/{page_id}/ocr')
def ocr_page(page_id):
    p=page_detail(page_id);return tasks.enqueue(p['project_id'],'ocr',{'page_id':page_id})
@app.get('/api/v1/pages/{page_id}/preview')
def page_preview(page_id):
    p=page_detail(page_id)
    if p['extension']!='.pdf': raise HTTPException(422,'PPT页面请查看原文件及提取的图片')
    from services.pdfium_runtime import render_page
    f=file_record(p['file_id']);image,_=render_page(str(security.safe_object(f['sha256'])),p['page_number']-1,1.25);path=DATA/'previews'/f'{page_id}.png';image.save(path);image.close();return FileResponse(path)
@app.get('/api/v1/images/{sha}')
def image(sha):
    # Require the asset to be reachable from an imported page or project artifact.
    if not db.one('SELECT id FROM pages WHERE images LIKE ? LIMIT 1',('%'+sha+'%',)) and not db.one('SELECT id FROM artifacts WHERE sha256=? LIMIT 1',(sha,)): raise HTTPException(404,'图片不存在')
    path=security.safe_object(sha)
    from PIL import Image
    try:
        with Image.open(path) as im: mime=Image.MIME.get(im.format,'image/png')
    except Exception: raise HTTPException(422,'不是可预览的图片')
    return FileResponse(path,media_type=mime)
@app.get('/api/v1/source-units/{sid}')
def source(sid):
    r=db.one('SELECT s.*,f.project_id,f.name,f.extension,p.page_number FROM sources s JOIN files f ON f.id=s.file_id LEFT JOIN pages p ON p.id=s.page_id WHERE s.id=?',(sid,))
    if not r: raise HTTPException(404,'来源不存在')
    return r
@app.post('/api/v1/projects/{pid}/search')
def search(pid,body:dict): body_project(pid);return parsers.search(pid,body.get('query',''),body.get('kind','research'),body.get('limit',12),file_ids=body.get('file_ids'),include_inactive=body.get('include_inactive',False))
@app.get('/api/v1/projects/{pid}/rules')
def get_rules(pid):
    body_project(pid)
    from .rule_workspace import workspace
    return workspace(pid)
@app.get('/api/v1/rules/{rid}/source')
def rule_source(rid):
    r=db.one('SELECT * FROM rules WHERE id=?',(rid,))
    if not r:raise HTTPException(404,'规则不存在')
    body_project(r['project_id'])
    if not r['source_id']:return {'source':None,'file':None,'page':None}
    source=db.one('SELECT * FROM sources WHERE id=?',(r['source_id'],))
    if not source:raise HTTPException(404,'规则原文已不存在')
    from .rule_source_context import read
    return {'source':source,'file':file_record(source['file_id']),'page':page_detail(source['page_id']) if source['page_id'] else None,
            'reading_context':read(r,source)}
@app.post('/api/v1/projects/{pid}/rules/extract')
def extract_rules(pid): body_project(pid);return tasks.enqueue(pid,'extract_rules',{})
@app.post('/api/v1/projects/{pid}/rules')
def add_rule(pid,body:dict):
    body_project(pid);statement=str(body.get('statement','')).strip()
    from .rule_lifecycle import validate_scope
    validate_scope(body.get('scope','global'),pid)
    if not statement: raise HTTPException(422,'规则内容不能为空')
    from .rule_engine import validate_execution,execution_key
    from .rule_workspace import validate_rule
    validate_rule(body)
    if body.get('state')=='machine_verified':raise HTTPException(422,'机器审核状态由自动校验生成')
    _,_,operations=validate_execution(body)
    if not body.get('rule_key'):body['rule_key']=execution_key(body.get('checker','manual'),body.get('value'))
    if body.get('source_id') and not db.one('SELECT s.id FROM sources s JOIN files f ON f.id=s.file_id WHERE s.id=? AND f.project_id=?',(body['source_id'],pid)):raise HTTPException(422,'规则原文不属于本项目')
    rid=db.uid();db.execute('INSERT INTO rules(id,project_id,category,scope,statement,modality,state,checker,rule_key,value,decision_note,operations,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(rid,pid,body.get('category','content'),body.get('scope','global'),statement,body.get('modality','mandatory'),body.get('state','confirmed'),body.get('checker','manual'),body.get('rule_key',''),db.dumps(body.get('value')),body.get('decision_note','用户新增要求'),db.dumps(operations),db.now()))
    if body.get('source_id'):
        if not db.one('SELECT s.id FROM sources s JOIN files f ON f.id=s.file_id WHERE s.id=? AND f.project_id=?',(body['source_id'],pid)):raise HTTPException(422,'规则原文不属于本项目')
        db.execute('UPDATE rules SET source_id=? WHERE id=?',(body['source_id'],rid))
    if 'operations' in body:db.execute('UPDATE rules SET operations=? WHERE id=?',(db.dumps(body['operations']),rid))
    if 'conditions' in body:db.execute('INSERT INTO rule_conditions VALUES(?,?)',(rid,db.dumps(body['conditions'])))
    from .rule_lifecycle import expose
    return expose(db.one('SELECT * FROM rules WHERE id=?',(rid,)))
@app.patch('/api/v1/rules/{rid}')
@db.atomic
def patch_rule(rid,body:dict):
    r=db.one('SELECT * FROM rules WHERE id=?',(rid,))
    if not r:raise HTTPException(404,'规则不存在')
    from .rule_lifecycle import check_edit,validate_scope
    check_edit(r,body)
    if 'scope' in body:validate_scope(body['scope'],r['project_id'])
    if body.get('state')=='machine_verified' and r['state']!='machine_verified':raise HTTPException(422,'请运行自动审核生成机器审核状态')
    prior_condition=db.one('SELECT expression FROM rule_conditions WHERE rule_id=?',(rid,))
    prior_conditions=db.loads(prior_condition['expression'],{}) if prior_condition else {}
    changed_fields=any(k in body and (db.dumps(body[k]) if k in ('value','operations') else body[k])!=r.get(k) for k in ('statement','scope','modality','checker','rule_key','value','operations','source_id','category')) or ('conditions' in body and body['conditions']!=prior_conditions)
    if r['state']=='machine_verified' and changed_fields and body.get('state')!='confirmed':body['state']='candidate'
    from .rule_engine import validate_execution,execution_key
    from .rule_workspace import validate_rule
    validate_rule(body)
    condition=db.one('SELECT expression FROM rule_conditions WHERE rule_id=?',(rid,))
    merged={**r,'value':db.loads(r['value']),'operations':db.loads(r['operations']),'conditions':db.loads(condition['expression'],{}) if condition else {},**body}
    validate_execution(merged)
    if ('checker' in body or 'value' in body) and 'rule_key' not in body:body['rule_key']=execution_key(merged['checker'],merged['value'])
    if 'source_id' in body and body['source_id'] and not db.one('SELECT s.id FROM sources s JOIN files f ON f.id=s.file_id WHERE s.id=? AND f.project_id=?',(body['source_id'],r['project_id'])):raise HTTPException(422,'规则原文不属于本项目')
    with db.transaction() as c:
        for key in ('statement','category','scope','modality','state','checker','rule_key','value','decision_note','operations','source_id'):
            if key in body:c.execute(f'UPDATE rules SET {key}=? WHERE id=?',(db.dumps(body[key]) if key in ('value','operations') else body[key],rid))
        if 'conditions' in body:c.execute('INSERT INTO rule_conditions VALUES(?,?) ON CONFLICT(rule_id) DO UPDATE SET expression=excluded.expression',(rid,db.dumps(body['conditions'])))
    from .knowledge_lineage import changed
    changed(r['project_id'],'rule',rid,'论文规则已修改，复用内容需复查')
    db.audit(r['project_id'],'edit_rule',{'id':rid,'previous':r,'changes':body})
    from .rule_lifecycle import record_human,expose
    after=db.one('SELECT * FROM rules WHERE id=?',(rid,));record_human({**r,'conditions':prior_conditions},after)
    return expose(after)
@app.post('/api/v1/projects/{pid}/rules/batch-review')
def batch_review_rules(pid,body:dict):
    body_project(pid);ids=body.get('rule_ids');state=body.get('state')
    if not isinstance(ids,list) or not ids or len(ids)>2000 or any(not isinstance(rid,str) for rid in ids):raise HTTPException(422,'请选择1至2000条规则')
    if state not in ('candidate','rejected'):raise HTTPException(422,'批量操作仅支持排除或恢复待确认；确认条款请逐条核对')
    selected=set(ids)
    valid={r['id'] for r in db.rows('SELECT id FROM rules WHERE project_id=?',(pid,))}
    if not selected.issubset(valid):raise HTTPException(422,'所选规则含其他项目或已不存在的条款')
    with db.transaction() as c:
        for rid in selected:c.execute('UPDATE rules SET state=? WHERE id=?',(state,rid))
    db.audit(pid,'batch_review_rules',{'rule_ids':sorted(selected),'state':state})
    from .knowledge_lineage import changed
    for rid in selected:changed(pid,'rule',rid,'规则批量状态已修改，复用内容需复查')
    return {'updated':len(selected),'state':state}
@app.post('/api/v1/projects/{pid}/rules/duplicates/merge')
def merge_duplicate_rules(pid,body:dict):
    from .rule_duplicates import merge
    body_project(pid)
    return merge(pid,body.get('canonical_id'),body.get('duplicate_ids'),review_id=body.get('review_id'),expected_fingerprint=body.get('expected_fingerprint'))

@app.post('/api/v1/projects/{pid}/rules/duplicates/review')
def review_duplicate_rules(pid,body:dict):
    from .duplicate_workflow import prepare
    body_project(pid)
    return prepare(pid,body.get('canonical_id'),body.get('duplicate_ids'))

@app.post('/api/v1/projects/{pid}/rules/duplicates/adopt')
def adopt_duplicate_review(pid,body:dict):
    from .duplicate_workflow import adopt
    body_project(pid)
    if not isinstance(body.get('review_id'),str) or not isinstance(body.get('expected_fingerprint'),str):raise HTTPException(422,'请选择当前复核记录')
    return adopt(pid,body['review_id'],body['expected_fingerprint'])

@app.get('/api/v1/projects/{pid}/rules/duplicates/reviews/{review_id}')
def get_duplicate_review(pid:str,review_id:str):
    from .duplicate_workflow import review_key
    body_project(pid)
    value=db.setting(review_key(pid,review_id),{})
    if not value:raise HTTPException(404,'重复资料复核记录不存在')
    return value
@app.post('/api/v1/projects/{pid}/rules/duplicates/{merge_id}/restore')
def restore_duplicate_rules(pid,merge_id:int):
    from .rule_duplicates import restore
    body_project(pid)
    return restore(pid,merge_id)
@app.post('/api/v1/projects/{pid}/rule-packages')
def publish_rules(pid): body_project(pid);return rules.publish(pid)
@app.get('/api/v1/projects/{pid}/sections')
def sections(pid):
    body_project(pid)
    rows=db.rows("SELECT s.*,r.text AS current_text,r.document AS current_document FROM sections s LEFT JOIN revisions r ON r.id=s.current_revision_id WHERE s.project_id=? AND s.state!='archived' ORDER BY s.position",(pid,))
    from .paper_plans import head as plan_head
    active=plan_head(pid)
    return [{**row,'plan_revision':active['revision_id']} for row in rows] if active else rows
@app.post('/api/v1/projects/{pid}/sections')
@db.atomic
def add_section(pid,body:dict):
    from .outline_workspace import guard
    guard(pid)
    from .paper_plans import head as plan_head
    expected=body.pop('plan_revision',None)
    if expected is not None and (plan_head(pid) or {}).get('revision_id')!=expected:raise HTTPException(409,{'code':'PLAN_VERSION_CONFLICT','message':'编辑期间方案已变化，请比较后重试'})
    from .input_validation import section_fields
    body=section_fields(body)
    body_project(pid)
    from .completion import active_sections,validate_outline
    sid=db.uid();position=db.one('SELECT COALESCE(MAX(position),0)+1 AS n FROM sections WHERE project_id=?',(pid,))['n']
    new={'id':sid,'parent_id':body.get('parent_id'),'dependencies':body.get('dependencies',[])}
    validate_outline(active_sections(pid)+[new])
    title=body.get('title','新章节');words=body.get('target_words',1500)
    if not title or len(title)>300 or not 0<=words<=300000:raise HTTPException(422,'章节标题或目标篇幅无效')
    from .paper_plan_edits import propose_section
    proposed=propose_section(pid,sid,{**body,'title':title,'target_words':words,'position':body.get('position',position)},new=True)
    if proposed is not None:return proposed
    with db.transaction() as c:
        c.execute('INSERT INTO sections(id,project_id,parent_id,title,kind,position,target_words,goal,dependencies) VALUES(?,?,?,?,?,?,?,?,?)',(sid,pid,new['parent_id'],title,body.get('kind','body'),body.get('position',position),words,body.get('goal',''),db.dumps(new['dependencies'])))
        c.execute('UPDATE projects SET outline_revision=outline_revision+1 WHERE id=?',(pid,))
    return security.require_section(sid)
@app.post('/api/v1/projects/{pid}/outline/template')
def outline_template(pid):
    p=body_project(pid)
    if not p['rule_package_id']: raise HTTPException(422,'请先发布论文规则包')
    if db.one('SELECT id FROM sections WHERE project_id=?',(pid,)): raise HTTPException(409,'已有提纲，请修改或追加章节，不会覆盖已有正文')
    templates={'software_system':[('摘要','abstract',350),('Abstract','abstract_en',350),('第一章 绪论','introduction',2000),('第二章 相关技术与研究现状','literature',2200),('第三章 需求分析','requirements',1800),('第四章 系统设计','system_design',3000),('第五章 系统实现','implementation',2800),('第六章 系统测试与结果分析','results',2000),('第七章 总结与展望','conclusion',1000)],'experimental':[('摘要','abstract',350),('Abstract','abstract_en',350),('绪论与相关研究','introduction',3000),('研究方法与实验设计','methods',3000),('实验结果','results',3000),('讨论','discussion',2200),('结论与展望','conclusion',1000)],'review':[('摘要','abstract',350),('引言','introduction',2000),('检索方法与筛选范围','methods',1800),('主题分类与比较','literature',5000),('问题与研究趋势','discussion',2500),('结论','conclusion',1000)]}
    chosen=templates.get(p['paper_type'],templates['experimental']);items=[]
    for title,kind,words in chosen: items.append(add_section(pid,{'title':title,'kind':kind,'target_words':words,'goal':'按已确认规则组织本节内容，材料不足时列出缺口。'}))
    dependencies=[s['id'] for s in items if s['kind'] not in ('abstract','abstract_en')]
    for s in items:
        if s['kind']=='abstract': db.execute('UPDATE sections SET dependencies=? WHERE id=?',(db.dumps(dependencies),s['id']))
        if s['kind']=='abstract_en': db.execute('UPDATE sections SET dependencies=? WHERE id=?',(db.dumps([x['id'] for x in items if x['kind']=='abstract']),s['id']))
    return sections(pid)
@app.patch('/api/v1/sections/{sid}')
@db.atomic
def patch_section(sid,body:dict):
    from .outline_workspace import guard
    guard(security.require_section(sid)['project_id'])
    from .paper_plans import head as plan_head
    expected=body.pop('plan_revision',None)
    if expected is not None and (plan_head(security.require_section(sid)['project_id']) or {}).get('revision_id')!=expected:raise HTTPException(409,{'code':'PLAN_VERSION_CONFLICT','message':'编辑期间方案已变化，请比较后重试'})
    from .input_validation import section_fields
    body=section_fields(body)
    s=security.require_section(sid)
    if body.get('state') not in (None,'empty','draft','user_reviewed'):raise HTTPException(422,'归档请使用专用接口')
    from .paper_plan_edits import propose_section
    proposed=propose_section(s['project_id'],sid,body)
    if proposed is not None:return proposed
    from .completion import active_sections,validate_outline
    validate_outline([{**n,**body} if n['id']==sid else n for n in active_sections(s['project_id'])])
    if body.get('state') not in (None,'empty','draft','user_reviewed'):raise HTTPException(422,'归档请使用专用接口')
    for key in ('title','kind','position','target_words','goal','dependencies','state','parent_id'):
        if key in body:
            if key=='dependencies':
                for dep in body[key]:
                    if dep==sid or security.require_section(dep)['project_id']!=s['project_id']: raise HTTPException(422,'章节依赖无效')
            db.execute(f'UPDATE sections SET {key}=? WHERE id=?',(db.dumps(body[key]) if key=='dependencies' else body[key],sid))
    db.execute('UPDATE projects SET outline_revision=outline_revision+1,updated_at=? WHERE id=?',(db.now(),s['project_id']))
    from .knowledge_lineage import changed
    changed(s['project_id'],'outline',sid,'章节计划已修改，复用内容需复查')
    if any(k in body for k in ('title','kind','goal','parent_id','dependencies')):documents.mark_downstream(s['project_id'],sid,'章节计划或依赖已修改')
    return security.require_section(sid)
@app.get('/api/v1/sections/{sid}/content')
def content(sid):
    s=security.require_section(sid);r=documents.current(s);return {'section':s,'revision':r,'document':db.loads(r['document']) if r else documents.text_document(''),'locks':[r['node_id'] for r in db.rows('SELECT node_id FROM locks WHERE section_id=?',(sid,))]}
@app.put('/api/v1/sections/{sid}/content')
def save_content(sid,body:dict): return documents.save(security.require_section(sid),body.get('document'),body.get('base_revision_id'))
@app.get('/api/v1/sections/{sid}/revisions')
def revisions(sid): security.require_section(sid);return db.rows('SELECT * FROM revisions WHERE section_id=? ORDER BY created_at DESC LIMIT 100',(sid,))
@app.post('/api/v1/sections/{sid}/restore')
def restore_revision(sid,body:dict):
    s=security.require_section(sid);r=db.one('SELECT * FROM revisions WHERE id=? AND section_id=?',(body['revision_id'],sid))
    if not r: raise HTTPException(404,'历史版本不存在')
    return documents.save(s,db.loads(r['document'],{}),body.get('base_revision_id'),kind='restore')
@app.put('/api/v1/sections/{sid}/locks')
def set_locks(sid,body:dict):
    s=security.require_section(sid);r=documents.current(s);valid={n.get('attrs',{}).get('nodeId') for n in documents.nodes(db.loads(r['document'],{}))} if r else set()
    if any(x not in valid for x in body.get('node_ids',[])): raise HTTPException(422,'锁定节点不存在')
    with db.transaction() as c:
        c.execute('DELETE FROM locks WHERE section_id=?',(sid,))
        for node in body.get('node_ids',[]): c.execute('INSERT INTO locks VALUES(?,?)',(sid,node))
    return {'node_ids':body.get('node_ids',[])}
@app.post('/api/v1/sections/{sid}/writing-tasks')
def create_writing(sid,body:dict,request:Request):
    s=security.require_section(sid)
    from .submission import signature,replay
    key=request.headers.get('idempotency-key')
    body['section_id']=sid
    digest=signature('write',body)
    old=replay(s['project_id'],key,digest,author=True)
    if old:return old
    p,_=tasks.writing_preflight(s['project_id'],body);body['rule_package_id']=p['rule_package_id']
    if s['kind']!='abstract_en' and body.get('reading_scope')!='selected_only':
        from .writing_continuity import status
        preview=status(s['project_id'],sid,mode='full_manuscript' if body.get('reading_scope')=='full_manuscript' else None)
        if not preview['can_load']:raise HTTPException(422,{'code':preview['code'],'message':preview['message']})
    from .memory_store import enqueue_author_task
    with db.transaction():
        old=replay(s['project_id'],key,digest,author=True)
        if old:return old
        created=enqueue_author_task(s['project_id'],'write',body,key)
        if key:db.execute('UPDATE task_request_signatures SET author_signature=? WHERE task_id=?',(digest,created['id']))
        return created
@app.get('/api/v1/sections/{sid}/writing-context')
def writing_context(sid):
    from .writing_continuity import status
    s=security.require_section(sid);return status(s['project_id'],sid)
@app.post('/api/v1/sections/{sid}/accept')
def accept(sid,body:dict,request:Request=None):
    from .writing_agent.adoption import adopt_legacy
    return adopt_legacy(sid,body,request.headers.get('idempotency-key','') if request else '')
@app.get('/api/v1/projects/{pid}/facts')
def facts(pid): body_project(pid);return db.rows('SELECT * FROM facts WHERE project_id=? ORDER BY created_at',(pid,))
@app.post('/api/v1/projects/{pid}/facts')
def add_fact(pid,body:FactPatch):
    from .resource_mutations import save_fact
    return save_fact(pid,body.model_dump())
@app.patch('/api/v1/facts/{fid}')
def patch_fact(fid,body:FactPatch):
    f=db.one('SELECT * FROM facts WHERE id=?',(fid,))
    if not f: raise HTTPException(404,'事实不存在')
    from .resource_mutations import save_fact
    return save_fact(f['project_id'],body.model_dump(exclude_unset=True),fid)
@app.get('/api/v1/projects/{pid}/references')
def references(pid): body_project(pid);return db.rows("SELECT * FROM bibliography WHERE project_id=? AND COALESCE(json_extract(metadata,'$._studio_deleted'),0)=0",(pid,))
@app.post('/api/v1/projects/{pid}/references')
def add_reference(pid,body:dict):
    from .reference_service import save,get
    row=save(pid,body.get('metadata',body),body.get('file_id'),verification=body.get('verification','unverified'))
    return get(pid,row['id'],False)
@app.patch('/api/v1/references/{rid}')
@db.atomic
def patch_reference(rid,body:dict):
    from .reference_service import update,get
    row=update(rid,body)
    return get(row['project_id'],rid,False)
@app.get('/api/v1/projects/{pid}/mentor-tasks')
def mentor_tasks(pid): body_project(pid);return db.rows('SELECT * FROM mentor_tasks WHERE project_id=?',(pid,))
@app.post('/api/v1/projects/{pid}/mentor-tasks')
@db.atomic
def add_mentor(pid,body:MentorCreate):
    body=body.model_dump()
    body_project(pid);sid=body.get('section_id') or None
    if sid and security.require_section(sid)['project_id']!=pid: raise HTTPException(422,'章节不属于项目')
    rid=db.uid();db.execute('INSERT INTO mentor_tasks VALUES(?,?,?,?,?,?,?)',(rid,pid,sid,body['comment'],'open','',db.now()));return {'id':rid}
@app.patch('/api/v1/mentor-tasks/{tid}')
@db.atomic
def patch_mentor(tid,body:MentorPatch):
    task=db.one('SELECT * FROM mentor_tasks WHERE id=?',(tid,))
    if not task: raise HTTPException(404,'意见不存在')
    values=body.model_dump(exclude_unset=True)
    db.execute('UPDATE mentor_tasks SET status=?,resolution=? WHERE id=?',(values.get('status',task['status']),values.get('resolution',task['resolution']),tid))
    from .knowledge_lineage import changed
    changed(task['project_id'],'mentor_task',tid,'修改意见已更新，复用内容需复查')
    return {'ok':True}
@app.get('/api/v1/projects/{pid}/terms')
def terms(pid): body_project(pid);return db.rows('SELECT * FROM terms WHERE project_id=?',(pid,))
@app.post('/api/v1/projects/{pid}/terms')
def add_term(pid,body:dict):
    body_project(pid);zh,en=term_values(body)
    db.execute('INSERT INTO terms VALUES(?,?,?,?) ON CONFLICT(project_id,zh) DO UPDATE SET en=excluded.en',(db.uid(),pid,zh,en));return terms(pid)

def term_values(body):
    zh=str(body.get('zh') or '').strip();en=str(body.get('en') or '').strip()
    if not zh or not en or len(zh)>300 or len(en)>600:raise HTTPException(422,'请填写有效的中英文术语')
    return zh,en

@app.patch('/api/v1/projects/{pid}/terms/{tid}')
def edit_term(pid,tid,body:dict):
    body_project(pid);old=db.one('SELECT * FROM terms WHERE id=? AND project_id=?',(tid,pid))
    if not old:raise HTTPException(404,'术语不存在于当前项目')
    zh,en=term_values(body)
    if db.one('SELECT id FROM terms WHERE project_id=? AND zh=? AND id!=?',(pid,zh,tid)):raise HTTPException(409,'该中文术语已存在，请编辑已有记录')
    db.execute('UPDATE terms SET zh=?,en=? WHERE id=?',(zh,en,tid));db.audit(pid,'term_edited',{'previous':old,'zh':zh,'en':en});return terms(pid)

@app.delete('/api/v1/projects/{pid}/terms/{tid}')
def delete_term(pid,tid):
    body_project(pid);old=db.one('SELECT * FROM terms WHERE id=? AND project_id=?',(tid,pid))
    if not old:raise HTTPException(404,'术语不存在于当前项目')
    db.execute('DELETE FROM terms WHERE id=?',(tid,));db.audit(pid,'term_deleted',old);return {'deleted':True}
@app.get('/api/v1/projects/{pid}/artifacts')
def artifacts(pid): body_project(pid);return db.rows('SELECT * FROM artifacts WHERE project_id=? ORDER BY created_at DESC',(pid,))
@app.post('/api/v1/projects/{pid}/artifacts')
def add_artifact(pid:str,file:UploadFile=File(...),kind:str=Form('figure'),metadata:str=Form('{}'),egress:str=Form('selected_content')):
    body_project(pid);data=file.file.read(MAX_FILE+1)
    if len(data)>MAX_FILE: raise HTTPException(422,'资源过大')
    if egress not in ('local_only','selected_content','allowed'):raise HTTPException(422,'研究产物外发策略无效')
    sha=security.put_blob(data);aid=db.uid();db.execute('INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)',(aid,pid,file.filename or '研究资源',kind,sha,db.dumps({**db.loads(metadata,{}),'egress':egress}),db.now()));return {'id':aid,'sha256':sha}
@app.post('/api/v1/projects/{pid}/analysis')
def analysis(pid,body:AnalysisRequest):
    body=body.model_dump()
    body_project(pid);f=file_record(body['file_id'])
    if f['project_id']!=pid or f['extension'] not in ('.csv','.xlsx'): raise HTTPException(422,'请选择本项目CSV或XLSX数据')
    import pandas as pd
    path=security.safe_object(f['sha256'])
    from .csv_reading import read_registered_frame
    frame=pd.read_excel(path,engine='openpyxl',sheet_name=body['sheet_name']) if f['extension']=='.xlsx' else read_registered_frame(f,body.get('csv_options'))[0]
    numeric=frame.select_dtypes(include='number');stats=db.loads(numeric.describe().to_json(force_ascii=False),{}) if len(numeric.columns) else {}
    result={'source_file_id':f['id'],'source_hash':f['sha256'],'operation':'descriptive_statistics','rows':len(frame),'columns':list(frame.columns),'missing':frame.isna().sum().to_dict(),'statistics':stats,'actual_execution':True,'timestamp':db.now()};aid=db.uid();sha=security.put_blob(db.dumps(result).encode());db.execute('INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)',(aid,pid,'描述性统计结果','analysis',sha,db.dumps(result),db.now()));return {'artifact_id':aid,**result}
@app.post('/api/v1/projects/{pid}/reviews')
def review_project(pid): body_project(pid);return tasks.enqueue(pid,'review',{})
@app.get('/api/v1/projects/{pid}/findings')
def get_findings(pid): body_project(pid);return db.rows("SELECT * FROM findings WHERE project_id=? AND status!='superseded' ORDER BY severity,created_at",(pid,))
@app.patch('/api/v1/findings/{fid}')
def resolve_finding(fid,body:FindingPatch):
    if not db.one('SELECT id FROM findings WHERE id=?',(fid,)):raise HTTPException(404,'检查结果不存在')
    db.execute('UPDATE findings SET status=? WHERE id=?',(body.status,fid));return {'ok':True}
@app.get('/api/v1/projects/{pid}/format')
def format_profile(pid): body_project(pid);return {'config':exports.format_config(pid),'template_sha256':db.setting('template:'+pid),'renderer_available':bool(exports.renderer())}
@app.put('/api/v1/projects/{pid}/format')
def save_format(pid,body:dict):
    body_project(pid);cfg={k:v for k,v in body.items() if k in exports.DEFAULT_FORMAT}
    if cfg.get('line_spacing_points') is None:cfg.pop('line_spacing_points',None)
    for k in ('font_size','line_spacing','line_spacing_points','first_line_chars','margin_top','margin_bottom','margin_left','margin_right'):
        if k in cfg and not 0<=float(cfg[k])<=100: raise HTTPException(422,'排版参数范围无效')
        if k in cfg:cfg[k]=float(cfg[k])
    if 'alignment' in cfg and cfg['alignment'] not in ('left','center','right','justify'):raise HTTPException(422,'段落对齐方式无效')
    for key in ('font','latin_font','heading_font'):
        if key in cfg and (not isinstance(cfg[key],str) or not cfg[key].strip() or len(cfg[key])>100):raise HTTPException(422,'请输入有效的字体名称')
    if 'font_size' in cfg and not 4<=float(cfg['font_size'])<=72:raise HTTPException(422,'正文字号须为4至72磅')
    if 'line_spacing' in cfg and not .5<=float(cfg['line_spacing'])<=4:raise HTTPException(422,'倍数行距须为0.5至4；固定行距请填写磅值')
    from .paper_format import resolve
    effective=resolve(pid,settings=cfg)['config']
    if effective.get('line_spacing_points') and effective['line_spacing_points']<effective['font_size']:raise HTTPException(422,'固定行距不能小于正文字号，以免裁切文字')
    if effective['margin_left']+effective['margin_right']>=195 or effective['margin_top']+effective['margin_bottom']>=280:raise HTTPException(422,'页边距没有为正文保留足够空间')
    db.set_setting('format:'+pid,cfg);return format_profile(pid)
@app.post('/api/v1/projects/{pid}/template')
def upload_template(pid:str,file:UploadFile=File(...)):
    body_project(pid);data=file.file.read(MAX_FILE+1)
    if len(data)>MAX_FILE or not (file.filename or '').lower().endswith('.docx'): raise HTTPException(422,'请上传DOCX模板')
    from docx import Document
    Document(io.BytesIO(data));sha=security.put_blob(data);db.set_setting('template:'+pid,sha);return {'sha256':sha,'verified':False,'message':'已保存；需导出样本并在目标软件验收'}
@app.post('/api/v1/projects/{pid}/exports')
def export(pid,body:dict):
    body_project(pid);key=body.pop('idempotency_key',None)
    if key is not None and not isinstance(key,str):raise HTTPException(422,'提交标识无效')
    task=tasks.enqueue(pid,'export',body,key)
    return {**task,'task_id':task['id'],'snapshot_id':db.loads(task['payload'],{}).get('_snapshot')}
@app.get('/api/v1/projects/{pid}/exports')
def export_list(pid):
    from .export_service import history
    return history(pid)
@app.get('/api/v1/exports/{eid}/files/{name}')
def export_download(eid,name):
    from .delivery_release import download
    path=download(eid,name)
    return FileResponse(path,filename=eid[:10]+'-'+path.name)
@app.post('/api/v1/backups')
def backup(body:dict): return tasks.enqueue(body.get('project_id'),'backup',{})
@app.get('/api/v1/backups')
def backups(): return db.rows('SELECT * FROM backups ORDER BY created_at DESC')
@app.get('/api/v1/backups/{bid}/download')
def download_backup(bid):
    b=db.one('SELECT * FROM backups WHERE id=?',(bid,))
    if not b: raise HTTPException(404,'备份不存在')
    return FileResponse(DATA/'backups'/b['filename'],filename='论文工作台备份.zip')
@app.post('/api/v1/backups/restore')
def restore_backup(file:UploadFile=File(...)): return exports.restore_backup(file.file)
@app.get('/api/v1/tasks')
def task_list(project_id:str|None=None,summary:bool=False,active_only:bool=False,
              limit:int=Query(100,ge=1,le=500),cursor:str|None=None,paginate:bool=False,request:Request=None):
    from .task_queries import page
    result=page(project_id,summary,active_only,limit,cursor)
    return result if paginate or cursor or request and getattr(request.state,'api_version',None)=='v2' else result['items']
@app.get('/api/v1/tasks/{tid}')
def task(tid):
    t=db.one('SELECT * FROM tasks WHERE id=?',(tid,))
    if not t: raise HTTPException(404,'任务不存在')
    if t['kind']=='write_paper':
        from .paper_writing import uncheckpointed_runs
        t['resume_requires_ack']=bool(uncheckpointed_runs(t)) if t['status'] not in ('queued','running','succeeded') else False
    t['payload']=db.loads(t['payload'],{});t['result']=db.loads(t['result']);t['error']=provider.readable_error(t['error'])
    if t['kind']=='rules_ai':
        from .rule_review_receipts import receipt
        t['review_receipt']=receipt(t)
    from .task_agents import view as agent_view
    t['subagents']=agent_view(t)
    from .autopilot_recovery import KINDS as recovery_kinds,describe as recovery_description
    if t['kind'] in recovery_kinds:t['recovery']=recovery_description(t)
    return t
@app.post('/api/v1/tasks/{tid}/cancel')
def cancel(tid):
    t=task(tid)
    with db.transaction():
        live=db.one('SELECT status FROM tasks WHERE id=?',(tid,))
        if live['status'] not in ('queued','running'):return task(tid)
        db.execute("""WITH RECURSIVE family(id) AS (
            SELECT id FROM tasks WHERE id=? UNION SELECT c.id FROM tasks c JOIN family f
            ON c.parent_task_id=f.id OR c.root_task_id=f.id OR json_extract(c.payload,'$.parent_task_id')=f.id
            WHERE c.project_id=?) UPDATE tasks SET cancel_requested=1,
            execution_state=CASE WHEN status='queued' THEN 'cancelled' ELSE execution_state END,
            acceptance_state=CASE WHEN status='queued' THEN 'blocked' ELSE acceptance_state END,
            status=CASE WHEN status='queued' THEN 'cancelled' ELSE status END,updated_at=?
            WHERE id IN (SELECT id FROM family) AND status IN ('queued','running')""",(tid,t['project_id'],db.now()))
        from .task_agents import close_cancelled
        for child in db.rows("SELECT * FROM tasks WHERE status='cancelled' AND (id=? OR (project_id=? AND json_extract(payload,'$.parent_task_id')=?))",(tid,t['project_id'],tid)):
            close_cancelled(child)
        from .deepagent_runtime import journal
        for research in db.rows("SELECT r.* FROM deepagent_runs r JOIN tasks owner ON owner.id=r.task_id WHERE r.project_id=? AND owner.status='cancelled' AND (owner.id=? OR json_extract(owner.payload,'$.parent_task_id')=?) AND r.status NOT IN ('completed','limited','cancelled','stale')",(t['project_id'],tid,tid)):
            journal.stop(db.one('SELECT * FROM tasks WHERE id=?',(research['task_id'],)),research,'cancelled','用户已从任务中心取消研究')
    return task(tid)
@app.post('/api/v1/tasks/{tid}/retry')
def retry(tid,body:dict):
    t=task(tid)
    from .autopilot_recovery import KINDS as recovery_kinds,resume as resume_autopilot
    if t['kind'] in recovery_kinds:
        if body.get('reconcile_billing') is True:
            from .autopilot_recovery import reconcile_billing
            reconcile_billing(tid)
        return task(resume_autopilot(tid)['id'])
    from .paper_plan_recovery import KINDS as plan_kinds,resume as resume_plan
    if t['kind'] in plan_kinds:return resume_plan(t['project_id'],tid,body)
    research=db.one("SELECT id FROM deepagent_runs WHERE task_id=? AND status NOT IN ('completed','limited') ORDER BY rowid DESC LIMIT 1",(tid,))
    if research:
        from .deepagent_runtime.api import resume as resume_research
        return resume_research(t['project_id'],research['id'])
    if t['kind']=='write_paper':
        from .paper_writing import resume
        original=db.one('SELECT * FROM tasks WHERE id=?',(tid,))
        return resume(original,body)
    if t['status'] not in ('failed','budget_blocked','cancelled','outcome_unknown','incomplete'): raise HTTPException(409,'任务当前不可重试')
    paid=db.one("SELECT id FROM generation_runs WHERE task_id=? AND (status IN ('completed','sent','pending','outcome_unknown') OR (?='paper_image' AND status='completed_invalid')) LIMIT 1",(tid,t['kind']))
    if (t['status'] in ('outcome_unknown','incomplete') or paid) and t['kind']!='export' and not body.get('acknowledge_possible_duplicate_charge'): raise HTTPException(422,'远端可能已执行；重试须明确知悉可能再次计费')
    payload=dict(t['payload'])
    if (t['kind'].startswith('knowledge_') or t['kind']=='graph_wiki_build') and body.get('acknowledge_possible_duplicate_charge'):
        payload['acknowledge_possible_duplicate_charge']=True
    if t['kind']=='rules_ai':
        payload['resume_task_id']=t['id']
        if body.get('retry_unknown'):payload['retry_unknown']=bool(body.get('acknowledge_possible_duplicate_charge'))
        if body.get('retry_invalid'):payload['retry_invalid']=bool(body.get('acknowledge_possible_duplicate_charge'))
    if 'provider_profile' in body:
        if body['provider_profile'] not in ('primary','gpt'):raise HTTPException(422,'重试接口选择无效')
        if t['kind'] not in ('project_brief','write','rules_ai','outline_ai','semantic_review','support_check','ocr','material_summary','material_summary_batch','provider_probe','provider_image_probe'):raise HTTPException(422,'此任务不使用模型接口')
        if body['provider_profile']=='gpt':model_routing.snapshot()
        payload['provider_profile']=body['provider_profile']
    if t['kind']=='export' and payload.get('_snapshot'):
        return tasks.enqueue(t['project_id'],t['kind'],payload,replay_snapshot=True)
    return tasks.enqueue(t['project_id'],t['kind'],payload)
ACKNOWLEDGEABLE=('outcome_unknown','failed','incomplete','budget_blocked','cancelled')
@app.post('/api/v1/tasks/{tid}/acknowledge')
def acknowledge_task(tid,body:dict|None=None):
    body=body or {}
    t=task(tid)
    if t['status'] not in ACKNOWLEDGEABLE: raise HTTPException(409,'只有已结束或结果待核实的任务可以标记核实')
    payload=dict(t['payload'])
    note=str(body.get('note') or '').strip()
    # 核实只记录人工确认痕迹，不改写任务结果，也不改变失败原因，
    # 便于之后仍然按原状态重试；只有远端状态未知的任务沿用旧的关闭语义。
    payload['acknowledged_at']=db.now()
    payload['acknowledged_status']=t['status']
    if note: payload['acknowledged_note']=note
    closed='acknowledged' if t['status']=='outcome_unknown' else t['status']
    db.execute('UPDATE tasks SET status=?,payload=?,updated_at=? WHERE id=?',(closed,db.dumps(payload),db.now(),tid))
    db.audit(t['project_id'],'task_acknowledged',{'task_id':tid,'previous_status':t['status'],'note':note,'generation_runs':db.rows('SELECT id,status FROM generation_runs WHERE task_id=?',(tid,))})
    return task(tid)
@app.get('/api/v1/tasks/{tid}/events')
async def task_events(tid:str,after:int=0):
    await run_http_io(task,tid,lane='status')
    def poll(seq):
        events=db.rows('SELECT * FROM task_events WHERE task_id=? AND id>? ORDER BY id',(tid,seq))
        state=db.one('SELECT status FROM tasks WHERE id=?',(tid,))
        return events,state['status'] if state else 'cancelled'
    async def stream():
        seq=after
        for _ in range(300):
            events,state=await run_http_io(poll,seq,lane='status')
            for e in events:
                seq=e['id'];yield f"id: {seq}\nevent: progress\ndata: {e['payload']}\n\n"
            if state not in ('queued','running'): yield 'event: done\ndata: '+db.dumps({'status':state})+'\n\n';break
            if not events: yield ': heartbeat\n\n'
            await asyncio.sleep(1)
    return StreamingResponse(stream(),media_type='text/event-stream',headers={'Cache-Control':'no-cache'})
@app.get('/api/v1/settings')
@provider.settings_atomic
def settings():
    cfg=provider.config();caps=db.setting('capabilities',{})
    if caps.get('base_url')!=cfg['base_url'] or caps.get('protocol')!=cfg['protocol']:caps={}
    elif caps.get('model') and caps['model']!=cfg['model']:caps={**caps,'generation':'not_tested'}
    return {'provider':cfg,'credential':security.key_status(),'capabilities':caps,'version':APP_VERSION,'data_directory':str(DATA),'renderer_available':bool(exports.renderer()),'account_usage':db.setting('account_usage')}
@app.put('/api/v1/settings')
@provider.settings_atomic
def save_settings(body:dict):
    if deepseek_profiles.enabled():
        deepseek_profiles.save_active(body)
        return settings()
    cfg={**provider.config(),**body.get('provider',{})};url=cfg['base_url'].rstrip('/');parsed=__import__('urllib.parse',fromlist=['urlparse']).urlparse(url)
    if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password: raise HTTPException(422,'中转站需使用不含凭据的HTTPS地址')
    if cfg['protocol'] not in ('openai','responses'): raise HTTPException(422,'协议无效，请使用 Chat Completions 或 Responses')
    if not isinstance(cfg['model'],str) or 'gemini' in cfg['model'].lower():raise HTTPException(422,'主模型请使用 DeepSeek，GPT 请配置到备选接口')
    if not isinstance(cfg.get('supports_images',False),bool):raise HTTPException(422,'图片能力开关格式无效')
    if not 128<=int(cfg['max_output_tokens'])<=1000000: raise HTTPException(422,'输出上限超出范围')
    for key in ('input_price','output_price'):
        if cfg.get(key) is not None and (not isinstance(cfg[key],(int,float)) or not __import__('math').isfinite(float(cfg[key])) or float(cfg[key])<0):raise HTTPException(422,'Token单价须为非负有限数值')
    if not 15<=float(cfg['timeout_seconds'])<=3600:raise HTTPException(422,'请求超时应在15至3600秒之间')
    if not 0<float(cfg['max_request_cost'])<=1000000:raise HTTPException(422,'单次预留费用必须为正数')
    if not 512<=int(cfg['context_limit'])<=2000000:raise HTTPException(422,'应用上下文预算范围无效')
    if type(cfg.get('max_attempts',5)) is not int or not 1<=cfg.get('max_attempts',5)<=5:raise HTTPException(422,'最多尝试次数（含首次）应为1至5的整数')
    cfg['base_url']=url;cfg={k:v for k,v in cfg.items() if k in provider.DEFAULT}
    if 'api_key' in body:
        if not isinstance(body['api_key'],str):raise HTTPException(422,'API key必须是单行文字')
        security.save_key(body['api_key'].strip())
    previous_cfg=provider.config();previous_url=previous_cfg['base_url']
    db.set_setting('provider',cfg)
    if 'api_key' in body or previous_url!=cfg['base_url']:db.set_setting('account_usage',None)
    if 'api_key' in body or previous_url!=cfg['base_url'] or previous_cfg['protocol']!=cfg['protocol']:db.set_setting('capabilities',{})
    elif previous_cfg['model']!=cfg['model']:
        caps=db.setting('capabilities',{});caps.update({'generation':'not_tested','streaming_generation':'not_tested','model':cfg['model']});db.set_setting('capabilities',caps)
    return settings()
@app.post('/api/v1/provider/models')
def provider_models(): return {'models':provider.models()}
@app.get('/api/v1/gpt-fallback/settings')
def gpt_settings():return model_routing.settings()
@app.put('/api/v1/gpt-fallback/settings')
def save_gpt_settings(body:dict):return model_routing.save_settings(body)
@app.post('/api/v1/gpt-fallback/models')
def gpt_models():return model_routing.models()
@app.post('/api/v1/gpt-fallback/probe')
def gpt_probe(body:dict):
    pid=body.get('project_id');security.require_project(pid);model_routing.snapshot()
    return tasks.enqueue(pid,'provider_probe',{'provider_profile':'gpt'})
@app.post('/api/v1/provider/probe-image')
def provider_image_probe(body:dict):
    pid=body.get('project_id');security.require_project(pid)
    profile=body.get('provider_profile','primary')
    if profile not in ('primary','gpt'):raise HTTPException(422,'图片测试接口选择无效')
    if profile=='gpt':model_routing.snapshot()
    return tasks.enqueue(pid,'provider_image_probe',{'provider_profile':profile})
@app.post('/api/v1/provider/account-usage')
def get_account_usage():return provider.account_usage()
@app.get('/api/v1/provider/account-usage/history')
def account_usage_history():return db.setting('account_usage_history',[])
@app.get('/api/v1/deepseek-pool/settings')
def pool_settings():return deepseek_pool.settings()
@app.put('/api/v1/deepseek-pool/settings')
def save_pool_settings(body:dict):return deepseek_pool.save_settings(body)
@app.post('/api/v1/deepseek-pool/endpoints/{endpoint_id}/key')
def save_pool_key(endpoint_id:str,body:dict):
    if not isinstance(body,dict) or 'api_key' not in body:raise HTTPException(422,'请求须包含 api_key')
    return deepseek_pool.save_endpoint_key(endpoint_id,body['api_key'])
@app.get('/api/v1/projects/{pid}/usage')
def usage(pid):
    body_project(pid)
    from .expense_evidence import ledger
    evidence={r['id']:r for r in ledger(pid)['runs']}
    return [{**r,'expense_basis':evidence[r['id']]} for r in db.rows('SELECT * FROM generation_runs WHERE project_id=? ORDER BY created_at DESC',(pid,))]
@app.post('/api/v1/usage/{rid}/settle')
def settle_usage(rid,body:dict):
    raise HTTPException(422,'不能仅凭手填金额结算；请通过费用依据账本导入可匹配该请求的服务商JSON凭证')
@app.get('/api/v1/projects/{pid}/audit')
def audit(pid): body_project(pid);return db.rows('SELECT * FROM audit WHERE project_id=? ORDER BY id DESC LIMIT 100',(pid,))
@app.post('/api/v1/projects/{pid}/outline/ai')
def ai_outline(pid): body_project(pid);return tasks.enqueue(pid,'outline_ai',{})

mount_api_routers(app,supplements=True)

frontend=Path(os.environ.get('PAPER_FRONTEND_DIR',str(ROOT/'frontend'/'dist'))).resolve()
if frontend.exists():
    app.mount('/assets',StaticFiles(directory=frontend/'assets',check_dir=False),name='assets')
    app.mount('/mathlive-fonts',StaticFiles(directory=frontend/'mathlive-fonts',check_dir=False),name='mathlive-fonts')
    @app.get('/{path:path}')
    def spa(path:str):
        if path=='api' or path.startswith('api/'):raise HTTPException(404,'接口不存在')
        return FileResponse(frontend/'index.html')

install_api_v2(app)
# Compress the final v2 envelope, after its JSON adaptation, including assets.
from starlette.middleware.gzip import GZipMiddleware
app.add_middleware(GZipMiddleware,minimum_size=2048,compresslevel=4)
from .http_io import install as install_http_io
install_http_io(app)
