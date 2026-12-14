"""Native source interpretation workspace and hash-fenced candidate import."""
import re,io,zipfile,hashlib
from functools import lru_cache
from fastapi import APIRouter,HTTPException
from . import db,security
from .rule_document_profiles import profile,digest,KINDS
router=APIRouter()

def file_row(pid,fid):
    file=db.one('SELECT f.*,sp.kind AS source_kind FROM files f LEFT JOIN file_source_profiles sp ON sp.file_id=f.id WHERE f.id=? AND f.project_id=?',(fid,pid))
    if not file:raise HTTPException(404,'原件不属于当前项目')
    return file

@router.get('/projects/{pid}/rules/source-workspace')
def workspace(pid):
    project=security.require_project(pid);decisions=db.setting('rule_document_profiles:'+pid,{})
    files=db.rows("SELECT f.*,sp.kind AS source_kind FROM files f LEFT JOIN file_source_profiles sp ON sp.file_id=f.id WHERE f.project_id=? AND f.role='rules' AND f.active=1 ORDER BY f.name",(pid,))
    result=[]
    for f in files:
        p=profile({**f,'file_id':f['id'],'file_sha256':f['sha256'],'source_file':f['name']},decisions.get(f['id']))
        result.append({'id':f['id'],'name':f['name'],'pages':f['pages'],'sha256':f['sha256'],'profile':p,'profile_revision':digest([f['sha256'],decisions.get(f['id'])]),'pending_identity':p['identity_status']!='reviewed_scope'})
    imports=db.setting('rule_audit_imports:'+pid,[])
    return {'schema':'rule.source.workspace.v1','files':result,'imports':imports,'package_id':project['rule_package_id'],
        'states':['extracted','interpretation_pending','identity_pending','adoption_pending','compiled','published','delivered','satisfaction_checked'],
        'coverage_is_not_satisfaction':True,'provider_calls':0}


@router.get('/projects/{pid}/rules/source-accounting')
def source_accounting(pid:str,offset:int=0,limit:int=20,only_pending:bool=True):
    if offset<0 or not 1<=limit<=100:raise HTTPException(422,'分页范围无效')
    from .rule_source_accounting import report
    return report(pid,offset,limit,only_pending)

@router.put('/projects/{pid}/files/{fid}/rule-profile')
@db.atomic
def save_profile(pid,fid,body:dict):
    file=file_row(pid,fid);saved=db.setting('rule_document_profiles:'+pid,{})
    if body.get('expected_revision')!=digest([file['sha256'],saved.get(fid)]):raise HTTPException(409,'原件或用途裁决已变化，请重新读取')
    if body.get('document_kind') not in KINDS or body.get('identity_status') not in {'course_unverified','cited_identity_pending','reviewed_scope'}:raise HTTPException(422,'文档用途或身份状态无效')
    if not isinstance(body.get('reason'),str) or not 8<=len(body['reason'].strip())<=1200:raise HTTPException(422,'请填写至少8字的原件适用依据')
    saved[fid]={k:body[k] for k in ('document_kind','identity_status','reason')};saved[fid]['reviewed_at']=db.now()
    db.set_setting('rule_document_profiles:'+pid,saved);db.audit(pid,'rule_document_profile_reviewed',{'file_id':fid,'decision':saved[fid],'authority_not_promoted':True})
    return {'saved':True,'requires_new_publication':True,'author_rules_unchanged':True}

@lru_cache(maxsize=32)
def native_pages(sha,extension):
    raw=security.safe_object(sha).read_bytes()
    if extension=='.pdf':
        from pypdf import PdfReader
        return tuple(page.extract_text() or '' for page in PdfReader(io.BytesIO(raw)).pages)
    from .parsers import parse_pages
    return tuple(p['text'] for p in parse_pages(raw,extension))

@router.get('/projects/{pid}/files/{fid}/rule-objects')
def objects(pid,fid,page:int=1):
    file=file_row(pid,fid)
    if page<1:raise HTTPException(422,'页码无效')
    if file['extension']=='.pdf':
        from .pdf_rule_contexts import extract
        rows=extract(file)
        return {'file_id':fid,'page':page,'schema':'tagged_pdf_rows','rows':[r for r in rows if page in r['pages']],'is_semantic_adoption':False}
    if file['extension']!='.pptx':raise HTTPException(422,'当前对象视图支持PPTX或带结构表的PDF')
    from .parsers import pptx_pages
    for p in pptx_pages(security.safe_object(file['sha256']).read_bytes()):
        if p['number']==page:
            from .ppt_objects import objects_on_page
            return {'file_id':fid,'page':page,'object_graph':{**p['object_graph'],'embedded_objects':objects_on_page(file,page)},'text':p['text'],'notes':p['notes']}
    raise HTTPException(404,'原页不存在')

def import_preview(pid,body):
    security.require_project(pid);package=body.get('package')
    if not isinstance(package,dict) or package.get('schema')!='source-grounded-rule-audit.v1' or package.get('project_id')!=pid:raise HTTPException(422,'审计包类型或项目不匹配')
    records=package.get('rules')
    if not isinstance(records,list) or not 1<=len(records)<=2000:raise HTTPException(422,'审计包需要1至2000条记录')
    files={f['sha256']:f for f in db.rows("SELECT * FROM files WHERE project_id=? AND role='rules' AND active=1 AND status='ready'",(pid,))}
    pages={ (p['file_id'],p['page_number']):p for p in db.rows('SELECT p.* FROM pages p JOIN files f ON f.id=p.file_id WHERE f.project_id=?',(pid,))}
    existing=db.rows('SELECT r.id,r.statement,r.state,r.modality,r.source_id,s.file_id,s.page_id FROM rules r LEFT JOIN sources s ON s.id=r.source_id WHERE r.project_id=? ORDER BY r.id',(pid,));retired=set(db.setting('retired_rule_ids:'+pid,[]))
    existing=[r for r in existing if r['id'] not in retired];results=[];seen_audit={}
    for record in records:
        if not isinstance(record,dict):raise HTTPException(422,'审计记录无效')
        s=record.get('source') or {};file=files.get(s.get('file_sha256'));quote=record.get('statement')
        if not isinstance(quote,str) or not quote.strip() or len(quote)>24000:raise HTTPException(422,'原文长度或类型无效')
        page=pages.get((file['id'],s.get('page'))) if file else None
        if not file or not page or page['review_state']=='not_applicable':raise HTTPException(409,'原件已变化、撤回或无法关联：'+str(record.get('id')))
        s={k:v for k,v in s.items() if k in {'origin','page','image_sha256','image_id'}}
        s.update(file_sha256=file['sha256'],file_name=file['name'],quote_hash=hashlib.sha256(quote.encode()).hexdigest())
        origin=s.get('origin')
        if origin=='native':
            texts=native_pages(file['sha256'],file['extension'])
            if not 1<=s['page']<=len(texts) or quote not in texts[s['page']-1]:raise HTTPException(422,'原文不能逐字回到原件：'+str(record.get('id')))
            at=texts[s['page']-1].find(quote);s.update(native_char_start=at,native_char_end=at+len(quote))
        elif origin=='image':
            images=db.loads(page['images'],[])
            if not s.get('image_sha256') or s['image_sha256'] not in {i.get('sha256') for i in images}:raise HTTPException(422,'图像摘录不属于该原页')
            # The package's claimed visual approval is never trusted as host verification.
        else:raise HTTPException(422,'不支持的原文类型')
        equal=next((r for r in existing if r['file_id']==file['id'] and r['page_id']==page['id'] and re.sub(r'\s+','',r['statement'])==re.sub(r'\s+','',quote)),None)
        anchor=(file['id'],page['id'],re.sub(r'\s+','',quote));duplicate=seen_audit.get(anchor);seen_audit.setdefault(anchor,record.get('id'))
        results.append({'duplicate_of_audit_id':duplicate,'audit_id':record.get('id'),'file_id':file['id'],'page_id':page['id'],'source':s,'statement':quote,
            'nature':record.get('nature'),'scope':next(iter(record.get('chapter_kinds') or ['global'])),'existing_rule_id':equal['id'] if equal else None,
            'proposed_state':'reference_only' if record.get('nature') in {'rubric','source_anomaly','workflow_reference'} else 'candidate',
            'interpretation':{k:record.get(k) for k in ('document_kind','pipeline_stages','target_component','conditions','deterministic_check','context_dependencies')},
            'image_verification':'pending_host_review' if origin=='image' else 'native_literal_checked'})
    result={'schema':'rule.audit.import.preview.v1','project_id':pid,'package_hash':digest(package),'items':results,
        'live_hash':digest(existing),'source_hash':digest([{k:p[k] for k in ('id','review_state','text','images')} for p in pages.values()]),
        'new_candidates':sum(not r['existing_rule_id'] and not r['duplicate_of_audit_id'] and r['proposed_state']=='candidate' for r in results),
        'new_references':sum(not r['existing_rule_id'] and not r['duplicate_of_audit_id'] and r['proposed_state']=='reference_only' for r in results),
        'existing_count':sum(bool(r['existing_rule_id']) for r in results),'published':False,'provider_calls':0}
    result['hash']=digest(result);return result

@router.post('/projects/{pid}/rules/audit-import/preview')
def preview_api(pid,body:dict):return import_preview(pid,body)

@router.post('/projects/{pid}/rules/audit-import/apply')
@db.atomic
def apply_import(pid,body:dict):
    package_hash=digest(body.get('package'));previous=db.setting('rule_audit_import:'+pid+':'+package_hash)
    if previous:return {**previous,'idempotent_replay':True}
    plan=import_preview(pid,body)
    if plan['hash']!=body.get('expected_hash'):raise HTTPException(409,'原件或条款已变化，请重新预览导入差异')
    created=[];associated=[];created_by_audit={}
    from .parsers import tokens
    for item in plan['items']:
        if item['duplicate_of_audit_id']:
            rid=created_by_audit[item['duplicate_of_audit_id']];associated.append(rid)
        elif item['existing_rule_id']:rid=item['existing_rule_id'];associated.append(rid)
        else:
            sid=db.uid();rid=db.uid();s=item['source'];locator={'kind':'audit_source_excerpt','page':s['page'],'audit_id':item['audit_id'],
                'file_sha256':s['file_sha256'],'extraction_origin':'unverified_image_transcript' if s['origin']=='image' else 'native',
                'evidence_asset_sha256':s.get('image_sha256'),'char_start':s.get('native_char_start'),'char_end':s.get('native_char_end')}
            db.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?)',(sid,item['file_id'],item['page_id'],db.dumps(locator),item['statement'],item['statement'],'rule_candidate','unverified_image_transcript' if s['origin']=='image' else 'native',0))
            db.execute('INSERT INTO source_fts VALUES(?,?)',(sid,tokens(item['statement'])))
            from .rule_registry import OPERATIONS,LABELS
            scope=item['scope'] if item['scope'] in LABELS else 'global'
            db.execute('INSERT INTO rules(id,project_id,source_id,statement,state,modality,scope,category,decision_note,created_at,operations) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                (rid,pid,sid,item['statement'],item['proposed_state'],'pending',scope,'content','独立原件审计导入；尚未采用。图像校对、身份和适用范围分别核对。',db.now(),db.dumps(list(OPERATIONS))))
            created.append(rid)
        created_by_audit[item['audit_id']]=rid
        interpretation_key='rule_audit_interpretation:'+pid+':'+rid
        previous_interpretation=db.setting(interpretation_key,{})
        db.set_setting(interpretation_key,{'package_hash':package_hash,'audit_id':item['audit_id'],'interpretation':item['interpretation'],'source':item['source'],'status':'interpretation_pending','not_adopted':True,
            'all_proposals':[*previous_interpretation.get('all_proposals',[]),{'audit_id':item['audit_id'],'interpretation':item['interpretation']}]})
    result={'package_hash':package_hash,'created_rule_ids':created,'associated_rule_ids':associated,'published':False,'provider_calls':0,'imported_at':db.now()}
    db.set_setting('rule_audit_import:'+pid+':'+package_hash,result);imports=db.setting('rule_audit_imports:'+pid,[]);db.set_setting('rule_audit_imports:'+pid,[*imports,result])
    db.audit(pid,'rule_audit_candidates_imported',result);return result

@router.get('/projects/{pid}/rules/source-supports')
def supports(pid):
    security.require_project(pid)
    authors=db.rows("SELECT id,statement FROM rules WHERE project_id=? AND source_id IS NULL AND state='confirmed'",(pid,))
    sources=db.rows("SELECT s.id,s.text,s.page_id,f.name,p.page_number FROM sources s JOIN files f ON f.id=s.file_id JOIN pages p ON p.id=s.page_id WHERE f.project_id=? AND f.role='rules' AND f.active=1 AND p.review_state!='not_applicable'",(pid,))
    results=[]
    for rule in authors:
        fragments=set(re.findall(r'[\u3400-\u9fff]{2,}|\d+(?:\.\d+)?',rule['statement']));ranked=[]
        for source in sources:
            score=sum(word in source['text'] for word in fragments)
            if score>=2:ranked.append({'source_id':source['id'],'file':source['name'],'page':source['page_number'],'score':score,'preview':source['text'][:300]})
        results.append({'rule_id':rule['id'],'statement':rule['statement'],'candidate_supports':sorted(ranked,key=lambda x:-x['score'])[:3],
            'adopted_supports':db.setting('rule_source_supports:'+pid+':'+rule['id'],{}),'support_revision':digest(db.setting('rule_source_supports:'+pid+':'+rule['id'],{})),
            'edit_revision':__import__('app.rule_semantics',fromlist=['revision']).revision(db.one('SELECT * FROM rules WHERE id=?',(rule['id'],))),'identity':'author_origin_preserved'})
    return {'items':results,'matching_is_not_authority_verification':True}

@router.put('/rules/{rid}/source-supports')
@db.atomic
def save_supports(rid,body:dict):
    rule=db.one('SELECT * FROM rules WHERE id=?',(rid,))
    if not rule:raise HTTPException(404,'规则不存在')
    from .rule_lifecycle import check_edit
    check_edit(rule,body);pid=rule['project_id'];security.require_project(pid);key='rule_source_supports:'+pid+':'+rid;current=db.setting(key,{})
    if body.get('expected_support_revision')!=digest(current):raise HTTPException(409,'来源支持记录已变化')
    source=db.one('SELECT s.id FROM sources s JOIN files f ON f.id=s.file_id WHERE s.id=? AND f.project_id=? AND f.active=1',(body.get('source_id'),pid))
    if not source or body.get('original_compared') is not True or len(str(body.get('reason','')).strip())<8:raise HTTPException(422,'请对照本项目原件并记录至少8字依据')
    value={'source_id':source['id'],'reason':body['reason'],'reviewed_at':db.now(),'author_origin_preserved':True};db.set_setting(key,value);db.audit(pid,'rule_source_support_linked',{'rule_id':rid,**value});return value


@router.get('/projects/{pid}/rules/interpretations')
def interpretations(pid):
    security.require_project(pid)
    records=db.rows('SELECT key,value FROM settings WHERE key LIKE ?',('rule_audit_interpretation:'+pid+':%',))
    identities=[r['key'].rsplit(':',1)[-1] for r in records];rows={}
    for offset in range(0,len(identities),300):
        batch=identities[offset:offset+300];marks=','.join('?' for _ in batch)
        rows.update({r['id']:r for r in db.rows('SELECT * FROM rules WHERE project_id=? AND id IN ('+marks+')',(pid,*batch))})
    unverified={r['id'] for r in db.rows("SELECT s.id FROM sources s JOIN files f ON f.id=s.file_id WHERE f.project_id=? AND s.method IN ('unverified_image_transcript','windows_ocr','visual_transcription')",(pid,))}
    for r in rows.values():
        if r.get('source_id') in unverified:
            from .rule_semantics import revision
            r['edit_revision']=revision(r)
    return {'items':[{'rule':rows.get(r['key'].rsplit(':',1)[-1]),'review':db.loads(r['value'],{})} for r in records],
        'source_statement_is_not_rewritten':True}

@router.get('/projects/{pid}/rules/cost-stages')
def cost_stages(pid):
    security.require_project(pid);groups={}
    # Manifests contain full historical request contexts. Project only the five
    # classification fields in SQLite instead of copying/parsing gigabytes in
    # Python merely to display a stage total. This reads the original ledger.
    rows=db.rows("SELECT status,cost,reserved,json_extract(CASE WHEN json_valid(manifest) THEN manifest ELSE '{}' END,"
        "'$.purpose','$.operation','$.stage','$.document_rule_version','$.cost_stage') AS rule_fields "
        'FROM generation_runs WHERE project_id=?',(pid,))
    for row in rows:
        purpose,operation,legacy_stage,version,cost_stage=db.loads(row['rule_fields'],[None]*5)
        purpose=str(purpose or operation or legacy_stage or '')
        if 'rule' not in purpose and not version:continue
        stage=cost_stage or ('rule_guide' if 'skill_summary' in purpose else 'rule_repair' if 'repair' in purpose else 'rule_visual_reading' if 'visual' in purpose or 'ocr' in purpose else 'rule_interpretation' if version else 'historical_unclassified_rule_work')
        bucket=groups.setdefault(stage,{'stage':stage,'requests':0,'known_cost':0,'unpriced_requests':0,'reserved':0,'statuses':{}})
        bucket['requests']+=1;bucket['reserved']+=row['reserved'];bucket['statuses'][row['status']]=bucket['statuses'].get(row['status'],0)+1
        if row['cost'] is None:bucket['unpriced_requests']+=1
        else:bucket['known_cost']+=row['cost']
    return {'stages':list(groups.values()),'inventory_pass':{'method':'local_deterministic','provider_calls':0},
        'scope':'实际保存的请求账本；历史未分类或未定价不补造；一次请求只归入一个阶段'}


@router.post('/rules/{rid}/verify-original')
@db.atomic
def verify_original(rid,body:dict):
    rule=db.one('SELECT * FROM rules WHERE id=?',(rid,))
    if not rule:raise HTTPException(404,'规则不存在')
    security.require_project(rule['project_id'])
    from .rule_lifecycle import check_edit,record_human
    check_edit(rule,body)
    source=db.one('SELECT * FROM sources WHERE id=?',(rule.get('source_id'),))
    if not source or source['method'] not in {'unverified_image_transcript','windows_ocr','visual_transcription'}:raise HTTPException(422,'这条来源不需要本图像转录校对流程')
    page=db.one('SELECT * FROM pages WHERE id=?',(source['page_id'],));file=file_row(rule['project_id'],source['file_id'])
    if not page or page['review_state']=='not_applicable' or not file['active']:raise HTTPException(409,'原件已撤回')
    sha=body.get('image_sha256');locator=db.loads(source['locator'],{})
    excerpt_images={locator.get('evidence_asset_sha256'),locator.get('asset_sha256')}-{None}
    page_images={x.get('sha256') for x in db.loads(page['images'],[]) if isinstance(x,dict)}
    if sha not in excerpt_images or sha not in page_images:
        raise HTTPException(422,'所核对图像不属于此摘录' + ('：本摘录登记的原图为 ' + '、'.join(sorted(excerpt_images)) if excerpt_images else '：该摘录尚未登记原图指纹，请重新导入或改用原文核对'))
    if body.get('original_compared') is not True or body.get('quote')!=rule['statement'] or len(str(body.get('reason','')).strip())<8:raise HTTPException(422,'请对照原图逐字核对当前原句并记录依据')
    sid=db.uid();new_locator={**locator,'extraction_origin':'manual','transcription_scope':'listed_passages_only','review_basis':'explicit_original_image_comparison','previous_source_id':source['id']}
    db.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?)',(sid,source['file_id'],source['page_id'],db.dumps(new_locator),rule['statement'],rule['statement'],'rule_candidate','manual',1))
    from .parsers import tokens
    db.execute('INSERT INTO source_fts VALUES(?,?)',(sid,tokens(rule['statement'])))
    db.execute('UPDATE rules SET source_id=? WHERE id=?',(sid,rid));after=db.one('SELECT * FROM rules WHERE id=?',(rid,));record_human(rule,after)
    key='rule_audit_interpretation:'+rule['project_id']+':'+rid;review=db.setting(key,{})
    db.set_setting(key,{**review,'status':'transcription_checked','not_adopted':True,'image_review':{'source_id':sid,'previous_source_id':source['id'],'image_sha256':sha,'reason':body['reason'],'reviewed_at':db.now(),'scope':'this_excerpt_not_the_entire_image'}})
    db.audit(rule['project_id'],'rule_original_excerpt_compared',{'rule_id':rid,'source_id':sid,'previous_source_id':source['id'],'image_sha256':sha,'state_preserved':True})
    return {'source_id':sid,'adopted':False,'identity_confirmed':False,'whole_image_verified':False,'rule_state':after['state']}


def validate_context_bindings(rule,bindings):
    if not rule.get('source_id'):raise HTTPException(422,'作者要求请使用支持来源链接；上下文绑定用于已有原文条款')
    if not isinstance(bindings,list) or not 1<=len(bindings)<=12:raise HTTPException(422,'上下文需选择1至12个原件片段')
    from .rule_semantics import source_contexts,source_issue
    contexts=source_contexts(rule['project_id'],[{'source_id':b.get('source_id')} for b in bindings if isinstance(b,dict)])
    result=[]
    for binding in bindings:
        source=contexts.get(binding.get('source_id')) if isinstance(binding,dict) else None;quote=binding.get('quote') if isinstance(binding,dict) else None
        if not source or not isinstance(quote,str) or not 8<=len(quote)<=4000 or source_issue({'source_id':source['id']},source):raise HTTPException(422,'上下文原件无效、已撤回或引句长度不合适')
        if not security.file_allows_remote(source['file_id'],rule['project_id']):raise HTTPException(422,'必要上下文的外发权限尚未开放')
        if db.loads(source.get('locator'),{}).get('extraction_origin') in {'windows_ocr','unverified_image_transcript','visual_transcription'}:raise HTTPException(422,'上下文图像观察尚未对照原件')
        if source['method'] not in {'native','native_supplement','embedded_native','manual','assistant_visual_excerpt','document_rule_context'}:raise HTTPException(422,'上下文观察尚未对照原件')
        if quote not in source['text']:raise HTTPException(422,'补充上下文不是所选来源中的连续原句')
        result.append({'source_id':source['id'],'quote':quote,'context_hash':source['context_hash'],'file_id':source['file_id'],'page':source['page_number'],'purpose':'interpretation_only_not_project_facts'})
    from .rule_document_profiles import list_dependencies
    combined='\n'.join(b['quote'] for b in result)
    for dep in list_dependencies(rule['statement'],combined):
        if dep.get('expected_members') and not dep['resolved']:raise HTTPException(422,'补充上下文仍缺少明确的列表成员')
    return result

@router.get('/rules/{rid}/context-candidates')
def context_candidates(rid):
    rule=db.one('SELECT r.*,s.file_id,p.page_number FROM rules r JOIN sources s ON s.id=r.source_id LEFT JOIN pages p ON p.id=s.page_id WHERE r.id=?',(rid,))
    if not rule:raise HTTPException(404,'来源不存在')
    security.require_project(rule['project_id'])
    rows=db.rows("SELECT s.id,s.text,s.method,p.page_number FROM sources s JOIN pages p ON p.id=s.page_id JOIN files f ON f.id=s.file_id WHERE f.project_id=? AND s.file_id=? AND f.active=1 AND p.review_state!='not_applicable' AND p.page_number BETWEEN ? AND ? AND s.method IN ('native','native_supplement','embedded_native','manual','assistant_visual_excerpt','document_rule_context') ORDER BY abs(p.page_number-?),s.id LIMIT 30",(rule['project_id'],rule['file_id'],max(1,(rule['page_number'] or 1)-2),(rule['page_number'] or 1)+2,rule['page_number'] or 1))
    return {'items':[{'id':r['id'],'label':'第'+str(r['page_number'])+'页 · '+r['method'],'text':r['text'][:4000]} for r in rows]}
