"""Portable school rule releases: immutable distribution, explicit local adoption."""
from copy import deepcopy
import hashlib,io,json,re,unicodedata,zipfile
from pathlib import PurePosixPath
from fastapi import APIRouter,HTTPException,UploadFile,File
from fastapi.responses import FileResponse
from . import db,security
from .rule_document_profiles import digest,KINDS
from .rule_registry import LABELS,OPERATIONS,STAGES,canonical

router=APIRouter()
SCHEMA='school-rule-bundle.v1'
LIMIT=8*1024*1024
META=('scope_type','title','school','college','major','degree','academic_year','version','publisher','description','license')
SEM_FIELDS={'schema','kind','document_kind','stages','target','chapter_kinds','operations','category','aggregation','confidence','requires_source_review','original_scope','authority','check_scope','example_boundary','obligations','compiled_check','compiled_checks','context','context_bindings','context_dependencies','source_anomalies','quantity_qualifiers','polish_action','counting_method'}

def fail(message,status=422):raise HTTPException(status,message)
def decoded(value,default):return db.loads(value,default) if isinstance(value,str) else value if value is not None else default

def metadata(value):
    if not isinstance(value,dict) or set(value)-set(META):fail('学校包发布信息包含未知字段')
    result={key:value.get(key,'') for key in META}
    if any(not isinstance(v,str) or len(v)>2000 or any(ord(c)<32 and c not in '\n\t' for c in v) for v in result.values()):fail('发布信息类型或长度无效')
    result={k:unicodedata.normalize('NFKC',v).strip() for k,v in result.items()}
    if any(any(ord(c)<32 for c in v) for k,v in result.items() if k!='description'):fail('名称和适用范围须为单行文字')
    if result['scope_type'] not in {'school','general_template'}:fail('请选择学校专用包或通用待适配模板')
    for key in ('title','publisher','license'):
        if not 1<=len(result[key])<=160:fail('包名称、发布者和使用说明须填写，且不超过160字')
    if result['scope_type']=='school' and not result['school']:fail('学校专用规则包必须填写学校名称')
    if result['scope_type']=='general_template' and any(result[k] for k in ('school','college','major')):fail('通用模板不能同时声明某所学校、学院或专业')
    if any(len(result[k])>120 for k in ('school','college','major','degree','academic_year')):fail('适用范围字段过长')
    if not re.fullmatch(r'(?:0|[1-9]\d{0,3})\.(?:0|[1-9]\d{0,3})\.(?:0|[1-9]\d{0,3})',result['version']):fail('版本使用主版本.次版本.修订号，例如1.0.0')
    if result['academic_year'] and not re.fullmatch(r'(?:19|20|21)\d{2}(?:-(?:19|20|21)\d{2})?',result['academic_year']):fail('适用学年使用2026或2026-2027格式')
    return result

def series(meta):return digest({k:meta[k].casefold() for k in META if k not in {'version','description','license'}})
def release_id(meta):return digest([series(meta),meta['version']])[:32]
def public_header(row):return {k:row[k] for k in ('id','metadata','artifact_sha256','status','rule_count','source_count','installed_at','trust') if k in row}
def get_release(identity,active=True):
    row=db.setting('school_rule_release:'+identity)
    if not isinstance(row,dict):fail('学校规则包不存在',404)
    if active and row['status']!='active':fail('此学校规则包已经撤回，不能用于新的采用或分发',409)
    return row

def scrub(value,mapping):
    if isinstance(value,str):return mapping.get(value,value)
    if isinstance(value,list):return [scrub(v,mapping) for v in value]
    if isinstance(value,dict):return {k:scrub(v,mapping) for k,v in value.items() if k not in {'blob','context_hash','basis_revision','basis_source_context_hash','file_id','file_sha256','page_id','source_context_ref','hash'}}
    return value

def seal(payload):return {**payload,'integrity':{'algorithm':'sha256','digest':digest(payload),'identity_verification':'checksum_only_not_publisher_authentication'}}

def validate_artifact(value):
    try:
        json.dumps(value,allow_nan=False)
        return _validate_artifact(value)
    except HTTPException:raise
    except (TypeError,KeyError,IndexError,ValueError,OverflowError,RecursionError,UnicodeError):fail('规则包结构、数值或引用无效')

def _validate_artifact(value):
    if not isinstance(value,dict) or set(value)!={'schema','metadata','rules','sources','integrity'} or value['schema']!=SCHEMA:fail('不是受支持的学校规则包')
    payload={k:value[k] for k in ('schema','metadata','rules','sources')}
    if not isinstance(value['integrity'],dict) or value['integrity'].get('algorithm')!='sha256' or value['integrity'].get('digest')!=digest(payload):fail('规则包校验和不一致，文件可能已被修改')
    if len(db.dumps(value).encode())>LIMIT:fail('规则包超过8MiB限制')
    meta=metadata(value['metadata'])
    if meta!=value['metadata']:fail('发布信息需要使用规范化文字')
    rows=value['rules'];sources=value['sources']
    if not isinstance(rows,list) or not 1<=len(rows)<=2000 or not isinstance(sources,list) or len(sources)>4000:fail('规则或来源条目数量无效')
    source_map={}
    for source in sources:
        if not isinstance(source,dict) or set(source)-{'key','name','original_sha256','original_page','text','verification'}:fail('来源字段无效')
        key=source.get('key');text=source.get('text')
        if not isinstance(key,str) or not re.fullmatch(r's-[a-f0-9]{24}',key) or key in source_map:fail('来源编号重复或无效')
        if not isinstance(text,str) or not 1<=len(text)<=100000:fail('来源摘录长度无效')
        if not isinstance(source.get('name'),str) or not source['name'] or len(source['name'])>250 or '/' in source['name'] or chr(92) in source['name']:fail('来源只能包含文件名称，不能含本机路径')
        if source.get('original_sha256') is not None and not re.fullmatch(r'[a-f0-9]{64}',str(source['original_sha256'])):fail('原件哈希无效')
        if source.get('original_page') is not None and (type(source['original_page']) is not int or not 1<=source['original_page']<=100000):fail('原件页码无效')
        if source.get('verification')!='publisher_excerpt_not_original_file':fail('分享文件中的摘录不能冒充原始文件已认证')
        source_map[key]=source
    seen=set()
    from .rule_engine import validate_execution
    from .rule_semantics import FROZEN_VERSIONS
    for row in rows:
        if not isinstance(row,dict) or set(row)-{'key','statement','scope','category','modality','checker','rule_key','value','operations','conditions','source_key','semantics','origin'}:fail('规则字段无效')
        key=row.get('key')
        if not isinstance(key,str) or not re.fullmatch(r'r-[a-f0-9]{24}',key) or key in seen:fail('规则编号重复或无效')
        seen.add(key)
        if not isinstance(row.get('statement'),str) or not 1<=len(row['statement'])<=24000:fail('规则原句长度无效')
        if row.get('scope') not in LABELS or row.get('category') not in {'content','format','reference','structure'} or row.get('modality') not in {'mandatory','recommended'}:fail('规则范围、类别或强度无效')
        validate_execution(row)
        if not isinstance(row.get('rule_key'),str) or len(row['rule_key'])>150:fail('检查器键值无效')
        source=source_map.get(row.get('source_key'))
        if row.get('source_key') and not source:fail('规则引用了不存在的来源')
        if source and row['statement'] not in source['text']:fail('规则原句不能逐字回到所附摘录')
        if row.get('origin')=='source_requirement' and not source:fail('来源要求缺少对应摘录')
        if row.get('origin') not in {'source_requirement','publisher_addition'}:fail('规则来源身份无效')
        sem=row.get('semantics')
        if not isinstance(sem,dict) or set(sem)-SEM_FIELDS or sem.get('schema') not in FROZEN_VERSIONS:fail('规则语义版本或字段不受当前程序支持')
        if sem.get('document_kind') not in KINDS or sem.get('category') not in {'content','format','reference','structure'}:fail('文档用途或语义类别无效')
        if sem.get('kind') not in {'constraint','workflow','reference','example','unresolved_context','unverified_observation','knowledge'} or type(sem.get('requires_source_review')) is not bool:fail('规则语义身份或待核状态无效')
        if sem['kind'] in {'unresolved_context','unverified_observation'} and not sem['requires_source_review']:fail('待解释或未核图像条款不能在分享时自动变为已核实')
        for field,allowed in (('stages',STAGES),('operations',OPERATIONS),('chapter_kinds',LABELS)):
            items=sem.get(field,[])
            if not isinstance(items,list) or len(items)>30 or any(not isinstance(x,str) or x not in allowed for x in items):fail('规则语义范围无效：'+field)
        if not sem.get('stages') or not sem.get('operations') or sem['operations']!=row['operations']:fail('规则执行范围与语义不一致')
        if not isinstance(sem.get('target'),str) or len(sem['target'])>100 or sem.get('aggregation') not in {'document','each_section','each_object'}:fail('作用对象或累计范围无效')
        if not isinstance(sem.get('compiled_checks',[]),list) or len(sem.get('compiled_checks',[]))>50:fail('复合检查器列表无效')
        compiled=[*sem.get('compiled_checks',[]),*([sem['compiled_check']] if sem.get('compiled_check') else [])]
        for check in compiled:
            if not isinstance(check,dict):fail('复合检查器无效')
            validate_execution({'checker':check.get('checker'),'value':check.get('value'),'operations':row['operations'],'conditions':{}})
        if not isinstance(sem.get('obligations',[]),list) or len(sem.get('obligations',[]))>200:fail('子义务数量无效')
        for obligation in sem.get('obligations',[]):
            span=obligation.get('source_span',{}) if isinstance(obligation,dict) else {};a=span.get('char_start');b=span.get('char_end')
            if type(a) is not int or type(b) is not int or not 0<=a<b<=len(row['statement']) or row['statement'][a:b]!=obligation.get('statement'):fail('子义务不能逐字回到规则原句')
        bindings=sem.get('context_bindings',[])
        if not isinstance(bindings,list) or len(bindings)>30:fail('上下文绑定无效')
        for binding in bindings:
            source=source_map.get(binding.get('source_id')) if isinstance(binding,dict) else None
            if not source or not isinstance(binding.get('quote'),str) or not binding['quote'] or binding['quote'] not in source['text']:fail('必要上下文缺失或不能逐字回到来源')
        context=sem.get('context')
        if context:
            source=source_map.get(context.get('source_id')) if isinstance(context,dict) else None
            if not source or not isinstance(context.get('text'),str) or context['text'] not in source['text']:fail('原文解释上下文缺失')
    return value

@db.read_session()
def build_release(pid,body):
    project=security.require_project(pid);meta=metadata(body.get('metadata'))
    if meta['scope_type']=='school':
        actual,changed,_=scope_state(pid,project)
        if changed:fail('项目实际学校或专业已变化，请先重新核对采用范围',409)
        if any(meta[k] and actual[k] and meta[k].casefold()!=actual[k].casefold() for k in PROFILE):fail('发布范围与项目已登记的学校、专业或学年不一致，请核对后发布',409)
    package=db.one('SELECT * FROM rule_packages WHERE id=? AND project_id=?',(project.get('rule_package_id'),pid))
    if not package:fail('请先完成当前项目规则审核并发布项目规则包',409)
    if package['id'] in db.setting('rule_package_execution_exclusions:'+pid,{}):fail('已停用的过渡规则包不能分发',409)
    rows=db.loads(package['rules'],[]);excluded=[];selected=[]
    from .rule_semantics import source_contexts,source_issue
    for row in rows:
        if not row.get('source_id') and body.get('include_author_rules') is not True:excluded.append({'rule_id':row['id'],'statement':row['statement'],'reason':'个人补充要求默认不分发'});continue
        if canonical(row['scope']) not in LABELS:fail('包含项目专属章节编号，请先改为通用章节范围：'+row['statement'][:80])
        selected.append(row)
    if not selected:fail('没有可供分发的规则')
    contexts=source_contexts(pid,selected)
    identifiers={row['id']:'r-'+hashlib.sha256(row['id'].encode()).hexdigest()[:24] for row in selected}
    identifiers.update({sid:'s-'+hashlib.sha256(sid.encode()).hexdigest()[:24] for sid in contexts})
    additions={sid:[] for sid in contexts}
    for row in selected:
        sem=row.get('semantics') or {};context=sem.get('context') or {}
        if context.get('source_id') in additions and context.get('text'):additions[context['source_id']].append(context['text'])
        for binding in sem.get('context_bindings',[]):
            if binding.get('source_id') in additions:additions[binding['source_id']].append(binding.get('quote',''))
    sources=[]
    for sid,source in contexts.items():
        if not security.file_allows_remote(source['file_id'],pid):fail('来源或必要上下文禁止分享，请先在资料权限中核对：'+source['source_file'],403)
        texts=[source['text']]
        for text in additions[sid]:
            if text and not any(text in existing for existing in texts):
                if text not in (source.get('page_text') or ''):fail('必要上下文不能回到当前原页，未生成分享文件',409)
                texts.append(text)
        excerpt='\n\n'.join(texts)
        upstream=decoded(source.get('locator'),{}).get('upstream') or {}
        sources.append({'key':identifiers[sid],'name':upstream.get('name') or source['source_file'].replace(chr(92),'/').rsplit('/',1)[-1],
            'original_sha256':upstream.get('original_sha256',source['file_sha256']),'original_page':upstream.get('original_page',source.get('page_number')),'text':excerpt,
            'verification':'publisher_excerpt_not_original_file'})
    portable=[]
    for row in selected:
        issue=source_issue(row,contexts.get(row.get('source_id')))
        if issue:fail('规则来源不可用于发布：'+issue,409)
        sem=row.get('semantics')
        if not sem:fail('此历史包缺少可移植语义，请先在项目中预览升级并发布新版',409)
        semantic=scrub({k:v for k,v in sem.items() if k in SEM_FIELDS},identifiers)
        value={k:deepcopy(row.get(k)) for k in ('statement','scope','category','modality','checker','rule_key')}
        value['scope']=canonical(value['scope'])
        value.update(key=identifiers[row['id']],value=decoded(row.get('value'),None),conditions=decoded(row.get('conditions'),{}),
            operations=deepcopy(semantic['operations']),source_key=identifiers.get(row.get('source_id')),
            semantics=semantic,origin='source_requirement' if row.get('source_id') else 'publisher_addition')
        portable.append(value)
    artifact=seal({'schema':SCHEMA,'metadata':meta,'rules':portable,'sources':sources})
    validate_artifact(artifact)
    preview={'metadata':meta,'rule_count':len(portable),'source_count':len(sources),'sources':sources,'excluded':excluded,
        'rules':[{'key':r['key'],'statement':r['statement'],'scope':r['scope'],'modality':r['modality'],'origin':r['origin']} for r in portable],
        'identity_verification':'发布者自述；校验和仅证明文件完整性','contains_original_files':False,
        'contains_project_body':False,'contains_billing_or_provider_settings':False,'host_package_version':package['version']}
    preview['hash']=digest([artifact,package['id']]);return artifact,preview

@router.post('/projects/{pid}/rule-library/publish-preview')
def publish_preview(pid,body:dict):return build_release(pid,body)[1]

def read_artifact(row):
    raw=security.safe_object(row['artifact_sha256']).read_bytes()
    if hashlib.sha256(raw).hexdigest()!=row['artifact_sha256']:fail('规则包文件损坏',409)
    return validate_artifact(json.loads(raw))

def install_artifact(artifact,origin=None):
    meta=artifact['metadata'];identity=release_id(meta);key='school_rule_release:'+identity
    raw=db.dumps(artifact).encode();sha=hashlib.sha256(raw).hexdigest();existing=db.setting(key)
    if existing:
        if existing['artifact_sha256']!=sha:fail('同一发布者、学校范围、名称和版本已存在不同内容，请增加版本号',409)
        if existing['status']!='active':fail('该版本已撤回，不能用重复导入恢复，请发布新版本',409)
        return {**public_header(existing),'idempotent':True}
    security.put_blob(raw)
    row={'id':identity,'metadata':meta,'artifact_sha256':sha,'status':'active','rule_count':len(artifact['rules']),
        'source_count':len(artifact['sources']),'installed_at':db.now(),'trust':'publisher_claim_checksum_only','origin':origin}
    db.set_setting(key,row);index=db.setting('school_rule_catalogue',[]);db.set_setting('school_rule_catalogue',[*index,identity])
    db.audit(origin['project_id'] if origin else None,'school_rule_release_installed',public_header(row));return public_header(row)

@router.post('/projects/{pid}/rule-library/releases')
@db.atomic
def publish_release(pid,body:dict):
    artifact,preview=build_release(pid,body)
    if body.get('expected_hash')!=preview['hash']:fail('发布信息或项目规则已变化，请重新预览',409)
    if body.get('distribution_ack') is not True:fail('请确认已核对规则与必要摘录的分享范围')
    project=security.require_project(pid)
    return install_artifact(artifact,{'project_id':pid,'package_id':project['rule_package_id']})

@router.get('/rule-library')
def catalogue(q:str=''):
    if len(q)>200:fail('查询过长')
    rows=[get_release(i,False) for i in db.setting('school_rule_catalogue',[])]
    rows=[public_header(r) for r in rows if q.casefold() in ' '.join(r['metadata'].values()).casefold()]
    rows.sort(key=lambda r:(r['metadata']['school'],r['metadata']['title'],tuple(int(x) for x in r['metadata']['version'].split('.'))),reverse=True)
    return {'items':rows,'scope':'当前工作台规则包库；下载后可分享给其他工作台','internet_publication':False}

@router.get('/rule-library/releases/{identity}/download')
def download(identity,format:str='zip'):
    row=get_release(identity);artifact=read_artifact(row)
    if format not in {'zip','json'}:fail('下载格式须为zip或json')
    if format=='json':sha=row['artifact_sha256'];media='application/json'
    else:
        guide=guide_text(artifact);stream=io.BytesIO()
        with zipfile.ZipFile(stream,'w',zipfile.ZIP_DEFLATED) as archive:
            for name,content in [('bundle.json',db.dumps(artifact)),('使用说明.md',guide),('规则原文.md',rule_text(artifact))]:
                info=zipfile.ZipInfo(name,(2026,1,1,0,0,0));info.compress_type=zipfile.ZIP_DEFLATED;archive.writestr(info,content.encode())
        sha=security.put_blob(stream.getvalue());media='application/zip'
    name=''.join('_' if ord(c)<32 or c in '/:*?"<>|' or c==chr(92) else c for c in artifact['metadata']['title'])[:80]+'-'+artifact['metadata']['version']+'.'+format
    return FileResponse(security.safe_object(sha),media_type=media,filename=name)

def guide_text(artifact):
    m=artifact['metadata'];scope=' / '.join(m[k] for k in ('school','college','major','degree','academic_year') if m[k]) or '通用待适配模板'
    return f"# {m['title']} V{m['version']}\n\n适用范围：{scope}\n\n发布者：{m['publisher']}（自述，非校方身份认证）\n\n使用说明：{m['license']}\n\n在论文规则 → 发布与设置 → 学校规则包发布与使用，上传本ZIP或bundle.json。先导入规则包库，再核对学校、专业、学年并预览采用差异，确认后才会供项目写作和导出使用。原个人要求保留；学校来源规则按预览切换并留存历史。\n\n不要把示例或研究流程当作本项目事实。规则原句与必要摘录保留；原始PDF/PPT、论文正文、密钥和费用记录不在分享包内。校验和只校验完整性。离线文件不会自动收到撤回或新版，需从发布者获取更新并重新导入预览。\n"

def rule_text(artifact):
    sources={s['key']:s for s in artifact['sources']};parts=['# 规则原文与来源摘录','']
    for r in artifact['rules']:
        source=sources.get(r.get('source_key'));parts.extend([f"## {r['key']} · {r['modality']} · {r['scope']}",r['statement'],
            '来源：'+(source['name']+'，原页 '+str(source.get('original_page')) if source else '发布者补充要求'),''])
    return '\n'.join(parts)

@router.post('/rule-library/import-preview')
def import_preview(file:UploadFile=File(...)):
    raw=file.file.read(LIMIT*3+1)
    if len(raw)>LIMIT*3:fail('上传文件超过24MiB；规则数据最多8MiB')
    if zipfile.is_zipfile(io.BytesIO(raw)):
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                names=archive.namelist()
                if len(names)!=len(set(names)) or set(names)-{'bundle.json','使用说明.md','规则原文.md'} or 'bundle.json' not in names:fail('ZIP只能包含bundle.json与随包说明文件')
                if sum(i.file_size for i in archive.infolist())>LIMIT*3 or any(i.flag_bits&1 or i.compress_type not in {zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED} for i in archive.infolist()):fail('ZIP展开后过大或包含加密文件')
                raw=archive.read('bundle.json')
        except (zipfile.BadZipFile,RuntimeError,OSError,NotImplementedError):fail('无法读取规则包ZIP')
    try:artifact=json.loads(raw)
    except (ValueError,UnicodeError,RecursionError):fail('无法读取规则包JSON')
    validate_artifact(artifact);sha=security.put_blob(db.dumps(artifact).encode())
    return {'artifact_sha256':sha,'metadata':artifact['metadata'],'rule_count':len(artifact['rules']),'source_count':len(artifact['sources']),
        'trust':'校验和通过，发布者身份及学校适用性仍需核对','already_installed':db.setting('school_rule_release:'+release_id(artifact['metadata'])) is not None,'activates_project':False}

@router.post('/rule-library/imports')
@db.atomic
def import_apply(body:dict):
    sha=body.get('artifact_sha256')
    if not isinstance(sha,str) or not re.fullmatch(r'[a-f0-9]{64}',sha):fail('导入预览编号无效')
    raw=security.safe_object(sha).read_bytes()
    if len(raw)>LIMIT or hashlib.sha256(raw).hexdigest()!=sha:fail('导入文件已损坏',409)
    try:artifact=validate_artifact(json.loads(raw))
    except (ValueError,UnicodeError,RecursionError):fail('导入文件无法解析',409)
    return install_artifact(artifact)

@router.post('/rule-library/releases/{identity}/withdraw')
@db.atomic
def withdraw(identity,body:dict):
    row=get_release(identity,False)
    if body.get('expected_sha256')!=row['artifact_sha256']:fail('规则包版本已变化',409)
    reason=body.get('reason')
    if not isinstance(reason,str) or not 8<=len(reason.strip())<=1200:fail('请填写至少8字的撤回原因')
    row.update(status='withdrawn',withdraw_reason=reason.strip(),withdrawn_at=db.now());db.set_setting('school_rule_release:'+identity,row)
    affected=db.rows("SELECT DISTINCT f.id,f.project_id FROM files f JOIN sources s ON s.file_id=f.id WHERE f.role='rules' AND json_valid(s.locator) AND json_extract(s.locator,'$.school_rule_release_id')=?",(identity,))
    for file in affected:db.execute('UPDATE files SET active=0 WHERE id=?',(file['id'],))
    for pid in {f['project_id'] for f in affected}:
        db.execute("UPDATE sections SET stale=1,stale_reason='已采用的学校规则包已撤回' WHERE project_id=? AND current_revision_id IS NOT NULL",(pid,))
    db.audit(None,'school_rule_release_withdrawn',{'id':identity,'reason':reason,'deactivated_files':[f['id'] for f in affected]});return public_header(row)

PROFILE=('school','college','major','degree','academic_year')
def project_profile(value):
    if not isinstance(value,dict) or set(value)-set(PROFILE):fail('项目学校范围无效')
    result={k:unicodedata.normalize('NFKC',value.get(k,'')).strip() if isinstance(value.get(k,''),str) else None for k in PROFILE}
    if any(v is None or len(v)>120 or any(ord(c)<32 for c in v) for v in result.values()) or not result['school']:fail('请填写项目实际学校，其他字段不超过120字')
    return result

def rule_stamp(rule):
    expression=db.one('SELECT expression FROM rule_conditions WHERE rule_id=?',(rule['id'],))
    return digest([rule,expression,db.setting('rule_semantic_override:'+rule['project_id']+':'+rule['id'])])

def scope_state(pid,project=None):
    project=project or security.require_project(pid);brief=decoded(project.get('brief'),{})
    brief=brief if isinstance(brief,dict) else {}
    stored=db.setting('school_rule_profile:'+pid) or {};actual={k:stored.get(k,'') for k in PROFILE};changed=[]
    for key in ('school','major'):
        value=brief.get(key)
        if isinstance(value,str) and value.strip():
            value=unicodedata.normalize('NFKC',value).strip()
            if stored.get(key) and stored[key].casefold()!=value.casefold():changed.append(key)
            actual[key]=value
    return actual,changed,stored

def attach_scope(pid,sources):
    selected=[s for s in sources.values() if 'school_rule_release_id' in str(s.get('locator',''))]
    if not selected:return
    actual,changed,_=scope_state(pid)
    for source in selected:
        source['_school_rule_scope']={'profile':actual,'changed':changed}

def adoption_preview(pid,body):
    project=security.require_project(pid);row=get_release(body.get('release_id',''));artifact=read_artifact(row);profile=project_profile(body.get('profile'))
    meta=artifact['metadata'];issues=[]
    if meta['scope_type']=='school':
        for key in PROFILE:
            if meta[key] and meta[key].casefold()!=profile[key].casefold():issues.append({'field':key,'expected':meta[key],'actual':profile[key],'reason':'学校包与项目适用范围不一致'})
    else:
        for key in ('degree','academic_year'):
            if meta[key] and meta[key].casefold()!=profile[key].casefold():issues.append({'field':key,'expected':meta[key],'actual':profile[key],'reason':'通用模板的限定范围仍需匹配'})
    previous=db.setting('school_rule_binding:'+pid);actual_profile,_,stored_profile=scope_state(pid,project)
    differs=any(existing.get(k) and existing[k].casefold()!=profile[k].casefold() for existing in (actual_profile,stored_profile) for k in PROFILE)
    if differs and body.get('switch_profile') is not True:issues.append({'reason':'项目学校或适用范围将变化，请明确选择切换学校范围'})
    brief=decoded(project.get('brief'),{});brief=brief if isinstance(brief,dict) else {}
    identity_changes=[{'field':k,'before':brief.get(k,''),'after':profile[k]} for k in ('school','major') if brief.get(k,'')!=profile[k]]
    current=db.rows('SELECT * FROM rules WHERE project_id=? ORDER BY id',(pid,));retired=set(db.setting('retired_rule_ids:'+pid,[]));visible=[r for r in current if r['id'] not in retired]
    if body.get('source_policy','replace_sources') not in {'replace_sources','keep_sources'}:fail('原有来源规则处理方式无效')
    previous_ids=set((previous or {}).get('rule_ids',[]))
    replacing=[r for r in visible if r.get('source_id') and (body.get('source_policy','replace_sources')=='replace_sources' or r['id'] in previous_ids)]
    modified=[r['id'] for r in replacing if r['id'] in (previous or {}).get('rule_stamps',{}) and rule_stamp(r)!=(previous or {})['rule_stamps'][r['id']]]
    if modified and body.get('replace_modified') is not True:issues.append({'reason':'包内条款存在本地修改，请先核对差异；覆盖本地修改须明确选择','rule_ids':modified})
    files=db.rows("SELECT id,sha256,role,active,egress,status FROM files WHERE project_id=? AND role='rules' ORDER BY id",(pid,))
    conditions=db.rows('SELECT rc.* FROM rule_conditions rc JOIN rules r ON r.id=rc.rule_id WHERE r.project_id=? ORDER BY rc.rule_id',(pid,))
    overrides=db.rows('SELECT key,value FROM settings WHERE key LIKE ? ORDER BY key',('rule_semantic_override:'+pid+':%',))
    old_rules={r['key']:r for r in read_artifact(get_release(previous['release_id'],False))['rules']} if previous else {}
    new_rules={r['key']:r for r in artifact['rules']}
    changes={'added':len(set(new_rules)-set(old_rules)),'removed':len(set(old_rules)-set(new_rules)),'changed':sum(old_rules[k]!=new_rules[k] for k in set(old_rules)&set(new_rules))}
    result={'release':public_header(row),'profile':profile,'previous_binding':previous,'issues':issues,'changes':changes,
        'incoming_rules':[{'key':r['key'],'statement':r['statement'],'modality':r['modality'],'requires_source_review':r['semantics'].get('requires_source_review',False)} for r in artifact['rules']],
        'incoming_rule_count':len(artifact['rules']),'retire_rule_ids':[r['id'] for r in replacing],
        'preserved_author_rule_ids':[r['id'] for r in visible if not r.get('source_id')],
        'retire_rules':[{'id':r['id'],'statement':r['statement']} for r in replacing],
        'modified_rule_ids':modified,'source_policy':body.get('source_policy','replace_sources'),'body_changes':0,'provider_calls':0,
        'target_rule_state_hash':digest([current,conditions,overrides]),'project_identity_changes':identity_changes}
    result['hash']=digest([row['artifact_sha256'],profile,stored_profile,project['rule_package_id'],project.get('brief'),current,conditions,overrides,files,sorted(retired),previous,
        {k:body.get(k,False) for k in ('switch_profile','replace_modified')},result['source_policy']])
    return artifact,result

@router.get('/projects/{pid}/rule-library/binding')
def binding(pid):
    project=security.require_project(pid);current=db.setting('school_rule_binding:'+pid);actual,changed,_=scope_state(pid,project)
    return {'binding':current,'profile':actual if any(actual.values()) else None,'profile_mismatch':changed,'release':public_header(get_release(current['release_id'],False)) if current else None}

@router.post('/projects/{pid}/rule-library/adoption-preview')
def adopt_preview_api(pid,body:dict):return adoption_preview(pid,body)[1]

def remap(value,mapping):
    if isinstance(value,str):return mapping.get(value,value)
    if isinstance(value,list):return [remap(v,mapping) for v in value]
    if isinstance(value,dict):return {k:remap(v,mapping) for k,v in value.items()}
    return value

def contract_basis(rule):
    return digest({k:decoded(rule.get(k),None) for k in ('id','source_id','statement','modality','scope','category','checker','rule_key','value','operations','conditions')})

def imported_semantics(rule,source):
    locator=decoded((source or {}).get('locator'),{})
    contract=locator.get('school_rule_contract')
    if not isinstance(contract,dict) or contract.get('basis')!=contract_basis(rule):return None
    value=deepcopy(contract['semantics']);override=rule.get('semantic_override')
    if (value.get('context') or {}).get('source_id')==rule.get('source_id'):value['context']['context_hash']=(source or {}).get('context_hash')
    if isinstance(override,dict):
        for key in ('document_kind','stages','target','chapter_kinds','operations','aggregation','context_bindings'):
            if key in override:value[key]=deepcopy(override[key])
        for obligation in value.get('obligations',[]):obligation['target']=value['target']
    value['hash']=digest({k:v for k,v in value.items() if k!='hash'});return value

def release_issue(source):
    locator=decoded((source or {}).get('locator'),{});identity=locator.get('school_rule_release_id')
    if not identity:return None
    row=db.setting('school_rule_release:'+identity)
    if not row or row['status']!='active':return '已采用的学校规则包已在本机撤回或缺失，请选择可用版本'
    scope=source.get('_school_rule_scope')
    if scope is None:
        if not source.get('project_id'):return '学校规则包来源缺少项目范围，不能继续使用'
        actual,changed,_=scope_state(source['project_id']);scope={'profile':actual,'changed':changed}
    if scope['changed']:return '项目学校或专业资料已变化，请重新核对并采用匹配的学校规则包'
    keys=PROFILE if row['metadata']['scope_type']=='school' else ('degree','academic_year')
    if any(row['metadata'][k] and row['metadata'][k].casefold()!=scope['profile'].get(k,'').casefold() for k in keys):return '学校规则包与当前项目学校、专业或学年不匹配'
    return None

@router.post('/projects/{pid}/rule-library/adopt')
@db.atomic
def adopt(pid,body:dict):
    artifact,preview=adoption_preview(pid,body)
    if body.get('expected_hash')!=preview['hash']:fail('项目规则、学校范围或发布版本已变化，请重新预览',409)
    if preview['issues']:fail({'code':'SCHOOL_RULE_APPLICABILITY','message':'请先处理适用范围或本地修改差异','items':preview['issues']},409)
    if body.get('applicability_ack') is not True:fail('请核对学校、专业、学年及发布者，并确认适用后采用')
    previous=preview['previous_binding'];identity=preview['release']['id']
    # An unchanged binding is a no-op; it must not manufacture project versions.
    if previous and previous.get('release_id')==identity and previous.get('profile')==preview['profile'] and previous.get('source_policy')==preview['source_policy'] and previous.get('target_rule_state_hash')==preview['target_rule_state_hash'] and not preview['modified_rule_ids']:
        project=security.require_project(pid)
        if project['rule_package_id']==previous['package_id']:return {**previous,'idempotent':True}
    db.set_setting('school_rule_profile:'+pid,preview['profile'])
    if preview['project_identity_changes']:
        project=security.require_project(pid);brief=decoded(project.get('brief'),{});brief=brief if isinstance(brief,dict) else {}
        brief={**brief,**{change['field']:change['after'] for change in preview['project_identity_changes']}}
        from .main import patch_project
        patch_project(pid,{'brief':brief})
    retired=set(db.setting('retired_rule_ids:'+pid,[]));retired.update(preview['retire_rule_ids']);db.set_setting('retired_rule_ids:'+pid,sorted(retired))
    if preview['source_policy']=='replace_sources':
        db.execute("UPDATE files SET active=0 WHERE project_id=? AND role='rules' AND active=1",(pid,))
    elif previous:
        for fid in previous.get('file_ids',[]):db.execute('UPDATE files SET active=0 WHERE id=? AND project_id=?',(fid,pid))
    file_id=db.uid();mapping={s['key']:db.uid() for s in artifact['sources']};mapping.update({r['key']:db.uid() for r in artifact['rules']})
    # The local file is an excerpt snapshot with its own hash, never the original PPT/PDF.
    text=rule_text(artifact)+'\n\n'+'\n\n'.join(s['text'] for s in artifact['sources'])
    name=artifact['metadata']['title']+' V'+artifact['metadata']['version']+'（发布摘录）.txt'
    # Include a local installation identity so reinstalls cannot violate file CAS uniqueness.
    text+='\n\n本地安装记录：'+file_id;blob=security.put_blob(text.encode())
    db.execute('INSERT INTO files(id,project_id,name,sha256,extension,size,role,egress,status,pages,created_at,active) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
        (file_id,pid,name,blob,'.txt',len(text.encode()),'rules','selected_content','ready',len(artifact['sources'])+sum(not r.get('source_key') for r in artifact['rules']),db.now(),1))
    db.execute('INSERT INTO file_source_profiles VALUES(?,?,?,?)',(file_id,'course_guidance','学校规则发布摘录；非原始文件身份认证',db.now()))
    source_pages={};source_text={};from_parser=__import__('app.parsers',fromlist=['tokens'])
    def add_source(sid,page_id,content,locator):
        db.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?)',(sid,file_id,page_id,db.dumps(locator),content,content,'rule','manual',0))
        db.execute('INSERT INTO source_fts VALUES(?,?)',(sid,from_parser.tokens(content)))
    for number,source in enumerate(artifact['sources'],1):
        page_id=db.uid();source_pages[source['key']]=page_id;source_text[source['key']]=source['text']
        db.execute('INSERT INTO pages(id,file_id,page_number,title,text,review_state,review_note) VALUES(?,?,?,?,?,?,?)',
            (page_id,file_id,number,source['name'],source['text'],'reviewed','用户确认采用发布摘录；未认证原文件'))
        add_source(mapping[source['key']],page_id,source['text'],{'kind':'school_rule_excerpt','school_rule_release_id':identity,'upstream':{k:source[k] for k in ('name','original_sha256','original_page')},'publisher_excerpt_only':True})
    rows=[];source_for_rule={};page_number=len(source_pages);artifact_sources={s['key']:s for s in artifact['sources']}
    for record in artifact['rules']:
        rid=mapping[record['key']];sid=db.uid();key=record.get('source_key');page_id=source_pages.get(key);content=source_text.get(key,record['statement'])
        if not page_id:
            page_number+=1;page_id=db.uid()
            db.execute('INSERT INTO pages(id,file_id,page_number,title,text,review_state,review_note) VALUES(?,?,?,?,?,?,?)',(page_id,file_id,page_number,'发布者补充要求',content,'reviewed','用户选择采用发布者补充要求'))
        upstream={k:artifact_sources[key][k] for k in ('name','original_sha256','original_page')} if key else {'name':'发布者补充要求','original_sha256':None,'original_page':None}
        add_source(sid,page_id,content,{'kind':'school_rule_excerpt','school_rule_release_id':identity,'portable_rule_key':record['key'],'publisher_excerpt_only':True,'upstream':upstream})
        row={k:deepcopy(record[k]) for k in ('statement','modality','scope','category','checker','rule_key')}
        row.update(id=rid,project_id=pid,source_id=sid,value=db.dumps(record['value']),operations=db.dumps(record['operations']),state='confirmed',decision_note='用户核对适用范围后采用学校发布包；发布者身份为自述',created_at=db.now())
        db.execute('INSERT INTO rules(id,project_id,source_id,statement,modality,scope,category,checker,rule_key,value,operations,state,decision_note,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',tuple(row[k] for k in ('id','project_id','source_id','statement','modality','scope','category','checker','rule_key','value','operations','state','decision_note','created_at')))
        if record['conditions']:db.execute('INSERT INTO rule_conditions VALUES(?,?)',(rid,db.dumps(record['conditions'])))
        row['conditions']=record['conditions'];rows.append(row);source_for_rule[rid]=record
    from .rule_semantics import source_contexts
    contexts=source_contexts(pid,[{'source_id':mapping[s['key']]} for s in artifact['sources']]+rows)
    for row in rows:
        record=source_for_rule[row['id']];sem=remap(record['semantics'],mapping)
        if sem.get('context'):
            context=sem['context'];primary=mapping.get(record.get('source_key'))
            if context['source_id']==primary:
                context['source_id']=row['source_id'];context['context_hash']=None
            else:
                bindings=sem.setdefault('context_bindings',[])
                if not any(b['source_id']==context['source_id'] and b['quote']==context['text'] for b in bindings):
                    bindings.append({'source_id':context['source_id'],'quote':context['text'],'purpose':'interpretation_only_not_project_facts'})
                context['context_hash']=contexts[context['source_id']]['context_hash']
        for binding in sem.get('context_bindings',[]):binding['context_hash']=contexts[binding['source_id']]['context_hash'];binding['file_id']=file_id
        for obligation in sem.get('obligations',[]):obligation['parent_rule_id']=row['id']
        if sem.get('compiled_check'):sem['compiled_check']['source_rule_id']=row['id']
        sem['document_profile']=contexts[row['source_id']]['document_profile']
        locator=db.loads(contexts[row['source_id']]['locator'],{});locator['school_rule_contract']={'basis':contract_basis(row),'semantics':sem}
        db.execute('UPDATE sources SET locator=? WHERE id=?',(db.dumps(locator),row['source_id']))
    from .rules import publish
    result=publish(pid,approved_source_retirements=preview['retire_rule_ids'])
    value={'release_id':identity,'package_id':result['id'],'package_version':result['version'],'profile':preview['profile'],
        'rule_ids':[r['id'] for r in rows],'file_ids':[file_id],'adopted_at':db.now(),'rule_stamps':{r['id']:rule_stamp(db.one('SELECT * FROM rules WHERE id=?',(r['id'],))) for r in rows},
        'source_policy':preview['source_policy']}
    value['target_rule_state_hash']=digest([db.rows('SELECT * FROM rules WHERE project_id=? ORDER BY id',(pid,)),db.rows('SELECT rc.* FROM rule_conditions rc JOIN rules r ON r.id=rc.rule_id WHERE r.project_id=? ORDER BY rc.rule_id',(pid,)),db.rows('SELECT key,value FROM settings WHERE key LIKE ? ORDER BY key',('rule_semantic_override:'+pid+':%',))])
    history=db.setting('school_rule_binding_history:'+pid,[]);db.set_setting('school_rule_binding_history:'+pid,[*history,{'before':previous,'after':value,'retired_rule_ids':preview['retire_rule_ids']}])
    db.set_setting('school_rule_binding:'+pid,value);db.set_setting('school_rule_profile:'+pid,preview['profile'])
    db.audit(pid,'school_rule_release_adopted',{'release_id':identity,'package_id':result['id'],'profile':preview['profile'],'retired_rule_ids':preview['retire_rule_ids'],'author_rules_preserved':preview['preserved_author_rule_ids']})
    return value
