"""Versioned advanced layout providers and explicit adoption into the knowledge head."""
import io
import re
import json
import math
import os
import shutil
import subprocess
import tempfile
import time
import zipfile
import httpx
from pathlib import Path
from urllib.parse import urlsplit
from fastapi import HTTPException
from . import db, security, tasks
from . import provider as model_provider
from . import research_records as store
from .parsing_wait import ParserWait, yield_to_autopilot
from .literature_connectors import http_client,download,public_url

PROVIDERS={'surya-local','surya-modal','mineru'}
SUPPORTED_EXTENSIONS={'.pdf','.pptx','.docx'}
LEGACY_LOCAL_SURYA='http://127.0.0.1:8769'

def local_surya_url():
    """Follow the port the local Surya launcher recorded; fall back to the documented default."""
    try:
        port=int((Path(__file__).resolve().parents[2]/'.runtime/surya.port').read_text(encoding='utf-8-sig').strip())
    except (OSError,ValueError):return LEGACY_LOCAL_SURYA
    return f'http://127.0.0.1:{port}' if 0<port<65536 else LEGACY_LOCAL_SURYA

def aligned_local_surya(cfg):
    """Show the recorded local address when the saved value is still the old fixed default."""
    data=(cfg.get('providers') or {}).get('surya-local') or {}
    if cfg.get('provider')!='surya-local' or str(data.get('url','')).rstrip('/')!=LEGACY_LOCAL_SURYA:return cfg
    url=local_surya_url()
    if url==LEGACY_LOCAL_SURYA:return cfg
    return {**cfg,'providers':{**(cfg.get('providers') or {}),'surya-local':{**data,'url':url}}}

def settings(pid,body=None):
    security.require_project(pid);key='studio:parsing:'+pid;cfg=db.setting(key,{'provider':'surya-local','providers':{'surya-local':{'url':local_surya_url()},'surya-modal':{'url':''},'mineru':{'url':'https://mineru.net','model':'vlm'}}})
    if body is not None:
        if body.get('provider') not in PROVIDERS:raise HTTPException(422,'解析服务类型无效')
        values={};secrets={}
        routing=body.get('routing',cfg.get('routing','selected'))
        if routing not in ('selected','capacity'):raise HTTPException(422,'解析协同策略无效')
        for provider,data in body.get('providers',{}).items():
            if provider not in PROVIDERS or not isinstance(data,dict):raise HTTPException(422,'解析服务配置无效')
            url=str(data.get('url','')).strip().rstrip('/')
            if url and (urlsplit(url).scheme not in ('https','http') or not urlsplit(url).hostname or urlsplit(url).username):raise HTTPException(422,'解析服务地址无效')
            if provider!='surya-local' and url and urlsplit(url).scheme!='https':raise HTTPException(422,'云解析服务需要 HTTPS')
            if 'api_key' in data:
                if not isinstance(data['api_key'],str) or len(data['api_key'])>8192 or '\n' in data['api_key'] or '\r' in data['api_key']:raise HTTPException(422,'解析凭证须为单行文字')
                secrets[provider]=data['api_key']
            capacity=data.get('max_concurrency',1)
            if type(capacity) is not int or not 1<=capacity<=4:raise HTTPException(422,'解析服务并发容量须为1至4')
            group=data.get('resource_group','')
            if not isinstance(group,str) or len(group)>100:raise HTTPException(422,'解析服务资源组无效')
            values[provider]={'url':url,'model':str(data.get('model','vlm'))[:100],'max_concurrency':capacity,'resource_group':group}
        for provider,secret in secrets.items():store.write_secret('parse:'+pid+':'+provider,secret)
        cfg={'provider':body['provider'],'routing':routing,'providers':{**cfg.get('providers',{}),**values}};db.set_setting(key,cfg)
    if body is None:cfg=aligned_local_surya(cfg)
    return {**cfg,'providers':{provider:{**data,'key_configured':bool(store.read_secret('parse:'+pid+':'+provider))} for provider,data in cfg.get('providers',{}).items()}}

def health(pid):
    cfg=settings(pid);provider=cfg['provider'];config=cfg['providers'].get(provider,{});url=config.get('url','').rstrip('/')
    if not url:return {'provider':provider,'ready':False,'message':'请先填写并保存解析服务地址。'}
    key=store.read_secret('parse:'+pid+':'+provider)
    if provider=='mineru':return {'provider':provider,'ready':None,'configured':bool(key),'message':'已保存 MinerU 凭证；提交文献时验证账号和配额。' if key else '请填写并保存 MinerU API Key。'}
    try:
        with http_client(url,timeout=15) as client:
            response=client.get(url+'/health',headers={'Authorization':'Bearer '+key} if key else {});response.raise_for_status();result=response.json()
        if not isinstance(result,dict):raise ValueError('invalid health response')
        ready=result.get('ready') is True
        return {**result,'provider':provider,'ready':ready,'message':'解析服务已就绪。' if ready else '服务已连接，但解析模型或 surya_layout / surya_ocr 尚未就绪，请完成服务依赖安装。'}
    except httpx.HTTPStatusError as error:
        message='访问凭证无效，请核对并保存凭证。' if error.response.status_code in (401,403) else '解析服务健康检查失败，请核对服务地址与服务日志。'
    except (httpx.RequestError,ValueError):
        message='无法连接解析服务，请先启动 Surya 服务并核对服务地址（本机自动选择的端口记录在 .runtime/surya.port）。'
    return {'provider':provider,'ready':False,'message':message}


def validate_original(original):
    if original['extension'].lower() not in SUPPORTED_EXTENSIONS:
        raise ValueError('高级解析支持 PDF、PPTX 和 DOCX；其他格式请使用原有本地解析，或先另存为 PDF。')


def document_pdf(task,original):
    """Upload a real PDF while keeping all results bound to the original hash."""
    validate_original(original)
    if original['extension'].lower()=='.pdf':
        raw=security.safe_object(original['sha256']).read_bytes()
    else:
        from .office_renderer import render_file
        tasks.event(task['id'],'将 Office 原件按原版式转换为 PDF',5)
        render_file(original)
        raw=(security.DATA/'previews'/(original['sha256']+'-office.pdf')).read_bytes()
    if not raw.lstrip().startswith(b'%PDF-'):raise ValueError('高级解析输入不是有效的 PDF，请检查原件或 Office 转换结果。')
    if len(raw)>120*1024*1024:raise ValueError('高级解析 PDF 不能超过 120MB。')
    return Path(original['name']).with_suffix('.pdf').name,raw

def check_cancel(task):
    row=db.one('SELECT cancel_requested,attempt FROM tasks WHERE id=?',(task['id'],))
    from .ai_runtime.admission import assert_held
    assert_held()
    if tasks.STOP.is_set() or row and (row['cancel_requested'] or row['attempt']!=task.get('attempt',row['attempt'])):raise InterruptedError('解析已停止；远端任务可能仍在处理，可用已保存的任务编号继续查询')

def normalize_blocks(payload):
    from services.pdf_layout import text_issues
    blocks=payload.get('blocks',[])
    if not blocks and isinstance(payload.get('pages'),list):
        blocks=[]
        for page in payload['pages']:
            for item in page.get('blocks',page.get('layout',[])):
                blocks.append({**item,'page':page.get('page',page.get('page_number',1)),'page_size':page.get('page_size')})
    if not isinstance(blocks,list) or len(blocks)>30000:raise ValueError('解析结果块数量无效')
    result=[]
    for index,raw in enumerate(blocks):
        if not isinstance(raw,dict):raise ValueError('解析结果块无效')
        label=str(raw.get('original_label',raw.get('type',raw.get('label','paragraph')))).lower()
        formula=label in ('equation','formula','math','textinlinemath')
        figure=label in ('picture','figure','image')
        marginal=label in ('pageheader','pagefooter','page_header','page_footer','header','footer','pagenumber','page_number')
        caption='\n'.join(item for key in ('image_caption','image_footnote') for item in (raw.get(key,[]) if isinstance(raw.get(key,[]),list) else [raw.get(key)]) if isinstance(item,str))
        text=(raw.get('latex') if formula else None) or raw.get('text') or raw.get('table_body') or raw.get('latex') or '\n'.join(item for item in raw.get('list_items',[]) if isinstance(item,str)) or caption
        if (not text or isinstance(text,str) and not text.strip()) and (figure or formula):text='[图片区域，需对照原页查看]' if figure else '[公式区域，需对照原页核对]'
        if not isinstance(text,str) or len(text)>200000:raise ValueError('解析结果文本过长')
        if not text.strip():continue
        structure=raw.get('table_structure')
        if 'table' in label and re.search(r'<table(?:\s|>)',text,re.I):
            from services.document_tables import html_table
            structure=html_table(text)
            if structure:text=structure['text']
        if isinstance(raw.get('page'),bool) or isinstance(raw.get('page_idx'),bool):raise ValueError('解析页码不能是布尔值')
        page=int(raw.get('page',raw.get('page_idx',0)+1));bbox=raw.get('bbox')
        if page<1 or page>10000:raise ValueError('解析页码无效')
        if bbox is not None and (not isinstance(bbox,list) or len(bbox)!=4 or any(isinstance(n,bool) or not isinstance(n,(int,float)) or not math.isfinite(n) for n in bbox)):raise ValueError('解析区域坐标无效')
        from .parse_contracts import geometry
        geometry({'bbox':bbox,'page_size':raw.get('page_size'),'confidence':raw.get('confidence')})
        kind='figure' if figure else 'formula' if formula else ('footer' if 'footer' in label or label in ('pagenumber','page_number') else 'header') if marginal else 'heading' if label in ('heading','title','sectionheader','section_header') or raw.get('text_level') else 'caption' if label in ('caption','table_caption','figure_caption','picture_caption') else 'table' if 'table' in label else 'paragraph'
        level=raw.get('heading_level',raw.get('level',raw.get('text_level')))
        if type(level) is not int or not 1<=level<=9:
            match=re.match(r'^\s*(\d+(?:\.\d+)*)[.、]?\s',text)
            level=min(9,len(match[1].split('.'))) if kind=='heading' and match else 1 if kind=='heading' else None
        result.append({'heading_level':level if kind=='heading' else None,'block_role':raw.get('block_role','list_item' if raw.get('list_items') else kind),'page':page,'type':kind,'text':text,'bbox':bbox,'page_size':raw.get('page_size'),'order':int(raw.get('order',raw.get('position',index))),
                       'confidence':raw.get('confidence'),'image_asset':raw.get('image_asset'),'canonical_geometry':raw.get('canonical_geometry'),'canonical_cells':raw.get('canonical_cells'),'cells':structure.get('cells',[]) if structure else raw.get('cells',[]),'table_structure':structure,'original_label':label,'coordinate_system':raw.get('coordinate_system','provider_coordinates'),
                       'excluded_from_body':bool(raw.get('excluded_from_body')) or marginal,'image_path':raw.get('image_path',raw.get('img_path')),
                       'issues':list(dict.fromkeys(raw.get('issues',[])+text_issues(text)+(['figure_requires_original_view'] if figure else ['formula_needs_original_review'] if formula else [])))})
    if not result:raise ValueError('解析服务未返回可用的结构化文本')
    return sorted(result,key=lambda item:(item['page'],item['order']))

def parse(task,body):
    body={key:value for key,value in body.items() if not key.startswith('_')}
    if 'file_ids' in body:return parse_batch(task,body)
    from .ai_runtime import cooperation_policy
    if cooperation_policy.for_task(task)['enabled']:return coordinated_parse(task,body)
    return selected_parse(task,body)


def selected_parse(task,body):
    try:
        return _parse(task,body)
    except ParserWait:
        raise
    except Exception as error:
        live=db.one('SELECT attempt FROM tasks WHERE id=?',(task['id'],))
        if live and live['attempt']!=task.get('attempt',live['attempt']):raise
        for record in store.list_records(task['project_id'],'parse_result',body['file_id']):
            if record['data'].get('task_id')==task['id'] and record['data'].get('status')=='processing':
                store.save(task['project_id'],'parse_result',{**record['data'],'status':'failed','error':security.redact(error)[:1500]},record['id'],record['owner_id'],record['revision'])
        raise


def _parse(task,body):
    pid=task['project_id'];cfg=body.get('_configuration') or settings(pid);provider=body.get('provider') or cfg['provider']
    if provider not in PROVIDERS:raise ValueError('解析 provider 无效')
    config=cfg['providers'].get(provider,{});base=config.get('url','').rstrip('/')
    if not base:raise ValueError('请先填写解析服务地址')
    local=provider=='surya-local' and urlsplit(base).hostname in ('127.0.0.1','localhost','::1')
    original=store.require_file(pid,body['file_id'],not local)
    validate_original(original)
    key=store.read_secret('parse:'+pid+':'+provider);headers={'Authorization':'Bearer '+key} if key else {}
    job=None
    existing=store.list_records(pid,'parse_result',original['id'])
    fingerprint=store.digest([provider,base,config.get('model'),original['sha256']])
    previous=next((row for row in reversed(existing) if row['data'].get('task_id')==task['id'] and row['data'].get('provider')==provider and row['data'].get('provider_fingerprint') in (None,fingerprint)),None)
    if body.get('_resume_record_id'):
        pinned=db.one("SELECT * FROM studio_records WHERE id=? AND project_id=? AND owner_id=? AND kind='parse_result' AND deleted_at IS NULL",(body['_resume_record_id'],pid,original['id']))
        pinned=store.unpack(pinned) if pinned else None
        if not pinned or pinned['data'].get('provider')!=provider or pinned['data'].get('provider_fingerprint') not in (None,fingerprint):raise ValueError('原解析作业身份不一致，未新建作业')
        previous=pinned
    if previous:
        from .ai_runtime.admission import bind_parser_receipt
        bind_parser_receipt(previous['id'])
    if previous and previous['data'].get('phase')=='submission_unknown' and not previous['data'].get('job_id'):raise ValueError('此前提交结果未明，请先核对远端状态，未重复创建任务')
    if not previous:
        previous=next((r for r in reversed(existing) if r['data'].get('provider')==provider and r['data'].get('provider_fingerprint')==fingerprint and r['data'].get('phase') in ('submission_unknown','uploading','processing','remote_completed') and r['data'].get('status')!='completed'),None)
    if previous and previous['data'].get('phase')=='submission_unknown' and not previous['data'].get('job_id'):raise ValueError('相同原件提交结果未明，未重复创建远端任务')
    if previous and previous['data'].get('status')=='completed':return previous
    if previous:job=previous['data'].get('job_id')
    check_cancel(task)
    name,data=document_pdf(task,original) if not job or previous['data'].get('upload_state') in ('pending','unknown') else (None,None)
    check_cancel(task)
    current=store.require_file(pid,original['id'],not local)
    if current['sha256']!=original['sha256']:raise ValueError('原件已变化，请重新提交解析。')
    tasks.event(task['id'],'提交结构化文档解析',10)
    with http_client(base,timeout=120) as client:
        if provider=='mineru':
            if not key:raise ValueError('MinerU API Key 未配置')
            public_url(base);api=base if base.endswith('/api/v4') else base+'/api/v4'
            if not job:
                intent={'provider':provider,'provider_fingerprint':fingerprint,'task_id':task['id'],'file_hash':original['sha256'],'status':'processing','phase':'submission_unknown','request_id':db.uid()}
                previous=store.save(pid,'parse_result',intent,previous['id'] if previous else None,original['id'],previous['revision'] if previous else None)
                before_parser_submit(task,previous)
                response=client.post(api+'/file-urls/batch',headers=headers,json={'files':[{'name':name,'data_id':original['id']}],'enable_formula':True,'model_version':config.get('model','vlm')});response.raise_for_status();value=response.json()
                if value.get('code') not in (None,0):raise ValueError('MinerU 拒绝任务：'+str(value.get('msg','')))
                job=value['data']['batch_id'];upload=value['data']['file_urls'][0];public_url(upload)
                previous=store.save(pid,'parse_result',{**previous['data'],'job_id':job,'upload_url':upload,'upload_state':'unknown','phase':'uploading'},previous['id'],original['id'],previous['revision'])
            if previous and previous['data'].get('upload_state') in ('pending','unknown'):
                upload=previous['data']['upload_url'];public_url(upload)
                check_cancel(task)
                response=client.put(upload,content=data);response.raise_for_status()
                previous=store.save(pid,'parse_result',{**previous['data'],'upload_state':'completed','phase':'processing'},previous['id'],original['id'],previous['revision'])
        else:
            if provider=='surya-modal':public_url(base)
            if not job:
                previous=store.save(pid,'parse_result',{'provider':provider,'provider_fingerprint':fingerprint,'task_id':task['id'],'file_hash':original['sha256'],'status':'processing','phase':'submission_unknown','request_id':db.uid()},previous['id'] if previous else None,original['id'],previous['revision'] if previous else None)
                before_parser_submit(task,previous)
                response=client.post(base+'/parse',headers=headers,files={'file':(name,data,'application/pdf')});response.raise_for_status();value=response.json()
                if value.get('blocks') or value.get('pages'):
                    previous=remote_phase(pid,previous,'remote_completed')
                    return save_result(task,original,provider,value,previous)
                job=value.get('job_id') or value.get('id')
                if not job:raise ValueError('Surya 服务未返回任务编号')
        record=store.save(pid,'parse_result',{**(previous['data'] if previous else {}),'provider':provider,'provider_fingerprint':fingerprint,'job_id':job,'task_id':task['id'],'file_hash':original['sha256'],'status':'processing','phase':'processing'},previous['id'] if previous else None,original['id'],previous['revision'] if previous else None)
        if not record['data'].get('poll_deadline_at'):
            record=store.save(pid,'parse_result',{**record['data'],'poll_deadline_at':time.time()+max(60,min(3600,int(body.get('timeout_seconds',1800))))},record['id'],original['id'],record['revision'])
        deadline=time.monotonic()+max(0,record['data']['poll_deadline_at']-time.time())
        first_poll=True
        while first_poll or time.monotonic()<deadline:
            first_poll=False
            check_cancel(task)
            url=api+'/extract-results/batch/'+job if provider=='mineru' else base+'/jobs/'+job
            response=client.get(url,headers=headers);response.raise_for_status();value=response.json()
            if provider=='mineru':
                if value.get('code') not in (None,0):raise ValueError('MinerU 任务查询失败：'+str(value.get('msg','')))
                items=value.get('data',{}).get('extract_result',[])
                item=next((item for item in items if item.get('data_id')==original['id']),items[0] if items else {});state=item.get('state')
                if state=='done':
                    record=remote_phase(pid,record,'remote_completed')
                    raw,_,_=download(item['full_zip_url'],maximum=300*1024*1024)
                    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                        if sum(info.file_size for info in archive.infolist())>600*1024*1024:raise ValueError('MinerU 结果解压体积过大')
                        name=next((name for name in archive.namelist() if name.endswith('_content_list.json') or name.endswith('content_list.json')),None)
                        if not name:raise ValueError('MinerU 结果缺少结构化 content_list.json')
                        payload={'blocks':json.loads(archive.read(name)),'_assets':import_result_assets(archive,original,task)}
                    return save_result(task,original,provider,payload,record)
                if state in ('failed','error'):
                    record=remote_phase(pid,record,'remote_failed')
                    raise ValueError(str(item.get('err_msg','MinerU 解析失败')))
            else:
                state=value.get('status') or value.get('state')
                if state in ('completed','done','succeeded'):
                    record=remote_phase(pid,record,'remote_completed')
                    result=value.get('result')
                    if not result:
                        response=client.get(base+'/jobs/'+job+'/result',headers=headers);response.raise_for_status();result=response.json()
                    return save_result(task,original,provider,result,record)
                if state in ('failed','error'):
                    record=remote_phase(pid,record,'remote_failed')
                    raise ValueError(str(value.get('error','Surya 解析失败')))
            tasks.event(task['id'],'解析服务处理中',45,{'provider':provider,'job_id':job,'remote_status':state})
            if time.monotonic()>=deadline:break
            yield_to_autopilot(task,record)
            tasks.STOP.wait(2)
    raise TimeoutError('解析等待超时，远端任务编号已保存，可从任务中心重试查询')

def before_parser_submit(task,record):
    try:
        from .ai_runtime.admission import bind_parser_receipt
        bind_parser_receipt(record['id']);check_cancel(task)
    except Exception as error:
        error.failure_phase='parser_before_submit';error.parse_request_id=record['data'].get('request_id')
        raise


def remote_phase(pid,record,phase):
    if not record:return record
    return store.save(pid,'parse_result',{**record['data'],'phase':phase},record['id'],record['owner_id'],record['revision'])


def save_result(task,original,provider,payload,record):
    from .parse_contracts import coverage, VERSION
    current=store.require_file(task['project_id'],original['id'])
    if current['sha256']!=original['sha256']:raise ValueError('原件已变化')
    blocks=normalize_blocks(payload)
    receipt=db.setting('parse_assets:'+task['id']+':'+original['id'],{})
    assets=receipt.get('assets',{}) if receipt.get('file_hash')==original['sha256'] else {}
    for block in blocks:
        path=str(block.get('image_path') or '').replace('\\','/')
        matches=[asset for name,asset in assets.items() if name==path or name.endswith('/'+path)] if path else []
        block['image_asset']=matches[0] if len(matches)==1 else None
    ledger=coverage(original,blocks)
    from .parse_contracts import canonical_geometry
    for block in blocks:
        mapping=canonical_geometry(block,ledger);block['canonical_geometry']=mapping
        if mapping['status']=='mapped':
            sx,sy=mapping['scale'];block['canonical_cells']=[{**cell,'provider_bbox':cell.get('bbox'),'bbox':[cell['bbox'][0]*sx,cell['bbox'][1]*sy,cell['bbox'][2]*sx,cell['bbox'][3]*sy] if cell.get('bbox') else None} for cell in block.get('cells',[])]
        elif block.get('bbox'):block['issues']=list(dict.fromkeys([*block['issues'],'geometry_mapping_required']))
    raw=db.dumps({'blocks':blocks,'provider':provider,'file_hash':original['sha256'],'coverage':ledger,'contract':VERSION}).encode()
    value={'provider':provider,'file_hash':original['sha256'],'blob_sha256':security.put_blob(raw),
        'status':'completed' if ledger['complete'] else 'partial','blocks':len(blocks),'pages':len(ledger['body_pages']),
        'coverage':ledger,'contract':VERSION,'task_id':task['id'],'human_reviewed':False}
    if record:value.update({k:record['data'][k] for k in ('job_id','provider_fingerprint','request_id','upload_state') if k in record['data']})
    return store.save(task['project_id'],'parse_result',value,record['id'] if record else None,original['id'],record['revision'] if record else None)


def result_preview(pid,identity,offset=0,limit=20):
    record=store.get(pid,identity,'parse_result')
    original=store.require_file(pid,record['owner_id'])
    if record['data'].get('status') not in ('completed','partial'):raise HTTPException(409,'解析结果尚未完成')
    if original['sha256']!=record['data']['file_hash']:raise HTTPException(409,'原件版本已变化，请重新解析')
    data=json.loads(security.safe_object(record['data']['blob_sha256']).read_bytes())
    blocks=normalize_blocks(data)
    from .parse_contracts import coverage
    ledger=coverage(original,blocks)
    head=db.one('SELECT p.* FROM knowledge_parses p JOIN knowledge_heads h ON h.parse_id=p.id WHERE h.file_id=?',(original['id'],))
    from .knowledge_units import parse_current
    from .layout_structure import engine,legacy_engine
    current=bool(head and head['engine'] in (engine(record),legacy_engine(record)) and parse_current(head,original))
    upgrade=bool(current and head['engine']!=engine(record))
    if current and original['role']=='rules' and not db.one("SELECT id FROM sources WHERE file_id=? AND method='advanced_layout' AND json_extract(locator,'$.parse_id')=?",(original['id'],head['id'])):current=False
    return {'record':record,'file_name':original['name'],'blocks':blocks[offset:offset+limit],'offset':offset,'total':len(blocks),'adopted':current,'structure_upgrade_available':upgrade,
            'coverage':ledger,'can_adopt':ledger['complete'],'uses':['资料识别','规则整理','文献归纳','写作证据检索']}


def layout_pages(original,blocks,ledger=None):
    if ledger is None:
        from .parse_contracts import coverage
        ledger=coverage(original,blocks)
    for number in range(1,ledger['expected_pages']+1):
        if not db.one('SELECT id FROM pages WHERE file_id=? AND page_number=?',(original['id'],number)):
            db.execute('INSERT INTO pages(id,file_id,page_number,title,text,images,notes,has_visual) VALUES(?,?,?,?,?,?,?,?)',
                       (db.uid(),original['id'],number,f'第 {number} 页','','[]','',1))
    db.execute("UPDATE files SET status='ready',pages=(SELECT COUNT(*) FROM pages WHERE file_id=?) WHERE id=?",(original['id'],original['id']))


def project_rule_sources(original,parse_id,blocks):
    if original['role']!='rules':return
    from .parsers import tokens
    by_page={}
    for block in blocks:by_page.setdefault(block['page'],[]).append(block)
    for number,items in by_page.items():
        if db.one("SELECT id FROM sources WHERE file_id=? AND method='advanced_layout' AND json_extract(locator,'$.parse_id')=? AND json_extract(locator,'$.page')=?",(original['id'],parse_id,number)):continue
        page=db.one('SELECT id FROM pages WHERE file_id=? AND page_number=?',(original['id'],number))
        text='\n\n'.join(item['text'] for item in items if not item.get('excluded_from_body'));identity=db.uid()
        if not text.strip():continue
        locator={'kind':'advanced_layout','page':number,'parse_id':parse_id,'regions':[{'bbox':item['bbox'],'order':item['order'],'type':item['type']} for item in items]}
        db.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?)',(identity,original['id'],page['id'],db.dumps(locator),text,text,'rule_candidate','advanced_layout',0))
        db.execute('INSERT INTO source_fts VALUES(?,?)',(identity,tokens(text)))

@db.atomic
def adopt(pid,identity,expected_revision,expected_head_id=None):
    from . import knowledge_units as units
    from .parsers import tokens
    record=store.get(pid,identity,'parse_result')
    if expected_head_id is not None:
        selected=db.one('SELECT parse_id FROM knowledge_heads WHERE file_id=?',(record['owner_id'],))
        if not selected or selected['parse_id']!=expected_head_id:raise HTTPException(409,'原文选择已变化，未覆盖新的人工选择')
    if record['revision']!=expected_revision or record['data'].get('status')!='completed':raise HTTPException(409,'解析结果尚未就绪或已更新')
    original=store.require_file(pid,record['owner_id'])
    if original['sha256']!=record['data']['file_hash']:raise HTTPException(409,'原文版本已变化')
    data=json.loads(security.safe_object(record['data']['blob_sha256']).read_bytes());blocks=normalize_blocks(data)
    from .parse_contracts import coverage
    ledger=coverage(original,blocks)
    if not ledger['complete']:raise HTTPException(409,'解析缺页，未替换原文：'+','.join(map(str,ledger['missing_pages'])))
    from . import literature_library
    staged=literature_library.managed(original)
    if not staged:layout_pages(original,blocks,ledger)
    from .layout_structure import engine as layout_engine,annotate
    engine=layout_engine(record);stamp=units.input_stamp(original)
    old=db.one('SELECT id FROM knowledge_parses WHERE file_id=? AND input_hash=? AND engine=?',(original['id'],stamp,engine))
    if old:
        if staged:
            literature_library.register_candidate(pid,old['id'])
            return {'parse_id':old['id'],'candidate':True,'human_reviewed':False}
        project_rule_sources(original,old['id'],blocks)
        return units.activate_parse(pid,old['id'])
    parse_id=db.uid();db.execute('INSERT INTO knowledge_parses(id,project_id,file_id,file_hash,input_hash,engine,strategy,created_at) VALUES(?,?,?,?,?,?,?,?)',(parse_id,pid,original['id'],original['sha256'],stamp,engine,'layout',db.now()))
    context=annotate(blocks,record['data']['provider'])
    for index,block in enumerate(blocks,1):
        if block.get('excluded_from_body'):continue
        structural=context[index];headings=structural['heading_path']
        uid=db.uid();mapping=block.get('canonical_geometry') or {};locator={'page':block['page'],'bbox':mapping.get('bbox'),'provider_bbox':block['bbox'],'geometry_status':mapping.get('status','unmapped'),'physical_page':ledger['physical'],'original_physical_page':original['extension']=='.pdf','coordinate_system':'pdf_points_top_left' if mapping.get('bbox') else block['coordinate_system'],'page_size':mapping.get('page_size',block['page_size']),'extraction_origin':record['data']['provider'],'layout_order':block['order'],'confidence':block.get('confidence'),'image_path':block.get('image_path'),'image_asset':block.get('image_asset'),'cells':block.get('canonical_cells') or block.get('cells',[]),'table_structure':{**block['table_structure'],'cells':block.get('canonical_cells') or block.get('cells',[])} if block.get('table_structure') else None,'rendition_id':ledger['rendition_id']}
        if locator.get('table_structure'):locator['table_structure']={k:v for k,v in locator['table_structure'].items() if k not in ('cells','text')}
        locator.update({key:structural[key] for key in ('block_id','context_links','heading_path','level','section_role','block_role','start','end') if key in structural})
        locator['char_start']=locator.pop('start');locator['char_end']=locator.pop('end');locator['parser_contract']='layout-structure-v2'
        db.execute('INSERT INTO knowledge_units(id,parse_id,ordinal,kind,text,content_hash,locator,heading_path,origin,issues) VALUES(?,?,?,?,?,?,?,?,?,?)',(uid,parse_id,index,block['type'],block['text'],units.digest(block['text']),db.dumps(locator),db.dumps(headings),record['data']['provider'],db.dumps(['layout_and_recognition_need_original_review',*block.get('issues',[])])))
        db.execute('INSERT INTO knowledge_unit_fts VALUES(?,?)',(uid,tokens(block['text'])));units.index_chunks(uid,block['text'])
    # Human observations remain separately addressable when a machine head changes.
    from .document_observations import observations
    sources=db.rows("SELECT s.*,p.page_number FROM sources s JOIN pages p ON p.id=s.page_id WHERE s.file_id=? AND s.method NOT IN ('native','native_supplement','document_rule_context','advanced_layout')",(original['id'],))
    for offset,observation in enumerate(observations(sources,db.setting('document_observation_supersessions',{}),preserve_unverified=True),len(blocks)+1):
        if not observation['text'].strip():continue
        source=next((s for s in sources if s['id'] in observation['source_ids']),None)
        if source is None:continue
        uid=db.uid();loc={**observation['locator'],'page':source['page_number'],'source_id':source['id'],'evidence_role':'independent_human_observation','context_stream':observation['origin']+':'+source['id']}
        db.execute('INSERT INTO knowledge_units(id,parse_id,ordinal,kind,text,content_hash,locator,heading_path,origin,issues) VALUES(?,?,?,?,?,?,?,?,?,?)',(uid,parse_id,offset,'image_observation',observation['text'],units.digest(observation['text']),db.dumps(loc),'[]',observation['origin'],db.dumps(observation['issues'])))
        db.execute('INSERT INTO knowledge_unit_fts VALUES(?,?)',(uid,tokens(observation['text'])));units.index_chunks(uid,observation['text'])
    db.set_setting('parse_contract:'+parse_id,ledger)
    if staged:
        literature_library.register_candidate(pid,parse_id)
        return {'parse_id':parse_id,'candidate':True,'human_reviewed':False,'units':len(blocks)}
    project_rule_sources(original,parse_id,blocks)
    units.activate_parse(pid,parse_id)
    from .knowledge_lineage import changed
    changed(pid,'file',original['id'],'当前解析版本已切换，译文、随记和派生内容需复查')
    # Structure adoption is independent of optional model availability.
    index_job=None
    with db.transaction() as connection:
        connection.execute('SAVEPOINT parse_optional_index')
        try:
            index_job=tasks.enqueue(pid,'evidence_knowledge_build',{'file_id':original['id'],'preserve_head':True})
        except Exception as error:
            connection.execute('ROLLBACK TO parse_optional_index')
            index_state={'state':'deferred','task_id':None,'full_text_available':True,'reason':security.redact(error.detail if isinstance(error,HTTPException) else error)[:500]}
        else:index_state={'state':'queued','task_id':index_job['id'],'full_text_available':True}
        finally:connection.execute('RELEASE parse_optional_index')
        db.set_setting('parse_index:'+parse_id,index_state)
    return {'parse_id':parse_id,'units':sum(not b.get('excluded_from_body') for b in blocks),'index_task_id':index_job['id'] if index_job else None,'indexing':index_state,'human_reviewed':False}

def convert_doc(data):
    from .word_conversion import convert_doc as convert
    return convert(data)


def import_result_assets(archive,original=None,task=None):
    from pathlib import PurePosixPath
    assets={}
    for entry in archive.infolist():
        path=PurePosixPath(entry.filename.replace('\\','/'))
        if path.is_absolute() or '..' in path.parts or ':' in str(path):raise ValueError('解析结果图片路径无效')
        if path.suffix.lower() not in ('.png','.jpg','.jpeg','.webp','.tif','.tiff','.bmp'):continue
        if entry.file_size>50*1024*1024:raise ValueError('解析结果图片过大')
        data=archive.read(entry)
        from PIL import Image
        with Image.open(io.BytesIO(data)) as image:
            if image.width*image.height>50_000_000:raise ValueError('解析结果图片像素过大')
            image.verify()
        assets[str(path)]={'sha256':security.put_blob(data),'extension':path.suffix.lower(),'archive_member':str(path)}
    if original and task:db.set_setting('parse_assets:'+task['id']+':'+original['id'],{'file_hash':original['sha256'],'assets':assets})
    return assets


def coordinated_parse(task,body):
    from .ai_runtime import cooperation_policy,admission
    policy=cooperation_policy.for_task(task);pid=task['project_id']
    snapshot=policy.get('parser_snapshot');cfg=(snapshot or {}).get('configuration') or settings(pid)
    live=settings(pid);selected=body.get('provider')
    candidates=[selected] if selected else ([cfg['provider']] if cfg.get('routing','selected')=='selected' else [cfg['provider'],*sorted(PROVIDERS-{cfg['provider']})])
    # A saved remote job always pins its provider; recovery polls it rather than resubmitting elsewhere.
    records=store.list_records(pid,'parse_result',body['file_id'])
    prior=next((row for row in reversed(records) if row['data'].get('task_id')==task['id'] and row['data'].get('provider') in PROVIDERS and (row['data'].get('status') in ('completed','partial') or row['data'].get('phase') in ('submission_unknown','uploading','processing','remote_completed'))),None)
    unresolved=db.one("SELECT * FROM studio_records WHERE project_id=? AND kind='parse_result' AND owner_id=? AND json_extract(data,'$.phase') IN ('submission_unknown','uploading','processing','remote_completed') AND COALESCE(json_extract(data,'$.status'),'') NOT IN ('completed','partial') ORDER BY created_at DESC,rowid DESC LIMIT 1",(pid,body['file_id']))
    if unresolved:
        if unresolved.get('deleted_at'):raise model_provider.ProviderError('此前解析作业仍待核对，原记录已移除；未新建作业',unknown=True)
        prior=store.unpack(unresolved)
    if prior:candidates=[prior['data']['provider']]
    eligible=[]
    for name in candidates:
        if name not in PROVIDERS:raise ValueError('解析provider无效')
        data=cfg.get('providers',{}).get(name,{})
        if not data.get('url'):continue
        current=live.get('providers',{}).get(name,{})
        if snapshot and {k:v for k,v in data.items() if k!='key_configured'}!={k:v for k,v in current.items() if k!='key_configured'}:
            continue
        secret=store.read_secret('parse:'+pid+':'+name)
        if snapshot:
            import hashlib
            if hashlib.sha256(secret.encode()).hexdigest()!=snapshot['credentials'].get(name):continue
        local=name=='surya-local' and urlsplit(data['url']).hostname in ('127.0.0.1','localhost','::1')
        if not local and not secret:continue
        original=store.require_file(pid,body['file_id'])
        if not local and not security.file_allows_remote(original['id'],pid):continue
        group=data.get('resource_group') or store.digest([data['url'],data.get('model'),'local' if local else secret])
        eligible.append((name,data,'parser:'+group))
    if not eligible:raise ValueError('没有符合任务配置快照、凭证及外发权限的解析服务')
    from .ai_runtime.work_plan import CURRENT
    unit=CURRENT.get();unit_id=(unit or {}).get('id')
    started=time.monotonic();last_wait_event=None
    while True:
        admission.check(task)
        with db.transaction():
            def load(item):return db.one("SELECT COUNT(*) AS n FROM runtime_resource_leases WHERE resource_key=? AND state IN ('active','unknown')",(item[2],))['n']
            for name,data,resource in sorted(eligible,key=load):
                original=store.require_file(pid,body['file_id'])
                fingerprint=store.digest([name,data['url'],data.get('model'),original['sha256']])
                context_key='parse-job:'+store.digest([pid,body['file_id'],name,fingerprint])
                unknown=db.one("SELECT lease_id,task_id,task_epoch FROM runtime_resource_leases WHERE resource_key=? AND state='unknown'",(context_key,))
                if unknown and not prior:
                    previous_task=db.one('SELECT status,attempt FROM tasks WHERE id=?',(unknown['task_id'],))
                    history=db.one("SELECT id FROM studio_records WHERE project_id=? AND owner_id=? AND kind='parse_result' AND json_extract(data,'$.provider')=? AND json_extract(data,'$.phase') IN ('submission_unknown','uploading','processing') LIMIT 1",(pid,body['file_id'],name))
                    if not history and previous_task and (previous_task['status']!='running' or previous_task['attempt']!=unknown['task_epoch']):
                        db.execute("UPDATE runtime_resource_leases SET state='released',updated_at=? WHERE lease_id=?",(time.time(),unknown['lease_id']))
                grant=admission.resume_parser_lease(task,context_key,unit_id) if prior else None
                if grant:break
                grant,_=admission._try(task,[('global:parsing',policy['parsing']),(resource,int(data.get('max_concurrency',1))),(context_key,1)],unit_id=unit_id)
                if grant:break
            else:grant=None
        if grant:
            from .ai_runtime.work_plan import CURRENT
            unit=CURRENT.get()
            if unit and unit.get('id'):db.execute("UPDATE work_units SET contract_json=json_set(contract_json,'$.implementation',?),updated_at=? WHERE id=?",(name,db.now(),unit['id']))
            safe_failure=False
            try:
                with admission.holding(grant):
                    try:return selected_parse(task,{**body,'provider':name,'_configuration':cfg,**({'_resume_record_id':prior['id']} if prior else {})})
                    except ParserWait:
                        raise
                    except Exception as error:
                        if prior:row=db.one("SELECT * FROM studio_records WHERE id=? AND project_id=? AND owner_id=?",(prior['id'],pid,body['file_id']))
                        else:row=db.one("SELECT * FROM studio_records WHERE project_id=? AND owner_id=? AND kind='parse_result' AND json_extract(data,'$.task_id')=? AND json_extract(data,'$.provider')=? ORDER BY created_at DESC,rowid DESC LIMIT 1",(pid,body['file_id'],task['id'],name))
                        current=store.unpack(row) if row else None
                        pending=current and current['data'].get('phase') in ('submission_unknown','uploading','processing') and current['data'].get('status') not in ('completed','partial')
                        live=db.one('SELECT attempt FROM tasks WHERE id=?',(task['id'],))
                        if live and live['attempt']!=task.get('attempt',live['attempt']):
                            if pending and getattr(error,'failure_phase',None)!='parser_before_submit':error.unknown=True
                            raise
                        rejection=isinstance(error,httpx.HTTPStatusError) and 400<=error.response.status_code<500
                        safe_failure=bool(not (current or {}).get('data',{}).get('job_id') and (isinstance(error,(httpx.ConnectError,httpx.ConnectTimeout)) or rejection or getattr(error,'failure_phase',None)=='parser_before_submit'))
                        if safe_failure and current:remote_phase(pid,current,'failed_before_submit')
                        if pending and not safe_failure:
                            admission.bind_parser_receipt(current['id'])
                            raise model_provider.ProviderError('解析作业结果尚未确认，已保留原服务与容量；请恢复查询原任务。'+security.redact(error)[:500],unknown=True) from error
                        raise
            except Exception:
                if safe_failure and cfg.get('routing')=='capacity' and not selected:
                    eligible=[item for item in eligible if item[0]!=name]
                    if eligible:prior=None;continue
                raise
        elapsed=time.monotonic()-started
        if last_wait_event is None or elapsed-last_wait_event>=5:
            unknown=db.one("SELECT COUNT(*) AS n FROM runtime_resource_leases WHERE resource_key='global:parsing' AND state='unknown'")['n']
            reason='旧解析作业结果待核实，容量仍保留' if unknown else '解析服务的可用容量不足'
            tasks.event(task['id'],f'等待高级解析服务容量 · 已等待 {int(elapsed)} 秒 · {reason}',10,
                {'waiting_reason':'parser_capacity','elapsed_seconds':int(elapsed),'unknown_jobs':unknown,'request_sent':False})
            last_wait_event=elapsed
        yield_to_autopilot(task)
        if elapsed>=policy['wait_seconds']:raise TimeoutError('等待高级解析服务容量超时，未提交新任务')
        if tasks.STOP.wait(.05):raise InterruptedError('解析执行器正在停止')


def parse_batch(task,body):
    from .ai_runtime.work_plan import run
    identities=body.get('file_ids')
    if not isinstance(identities,list) or not 1<=len(identities)<=100 or any(not isinstance(identity,str) for identity in identities):raise ValueError('批量解析需要1至100个原件ID')
    identities=list(dict.fromkeys(identities));operations={};inputs={};expected={}
    for identity in identities:
        original=store.require_file(task['project_id'],identity);validate_original(original);expected[identity]=original['sha256']
        def operation(identity=identity,original=original):
            if body.get('only_missing'):
                from .material_quality import summary
                quality=summary(original)
                visual=db.one('SELECT COUNT(*) AS n FROM pages WHERE file_id=? AND has_visual=1',(identity,))['n']
                if quality['state']=='extracted' and quality['pages'] and not quality['sparse_pages'] and not visual:
                    return {'file_id':identity,'skipped':'现有原文无待增强页面','requires_human_review':True}
            return parse(task,{key:value for key,value in {**body,'file_id':identity}.items() if key!='file_ids'})
        operations[identity]=operation;inputs[identity]={'file_id':identity,'sha256':original['sha256'],'provider':body.get('provider'),'only_missing':bool(body.get('only_missing'))}
    def guard():
        for identity,sha in expected.items():
            if store.require_file(task['project_id'],identity)['sha256']!=sha:raise ValueError('批量解析原件已变化')
    results=run(task,'advanced-parse','parsing',operations,inputs=inputs,guard=guard)
    return {'files':len(identities),'results':list(results.values()),'requires_adoption':True,'requires_human_review':True}
