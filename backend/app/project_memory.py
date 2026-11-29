"""Project memory reuses versioned notes, source permissions and immutable blobs."""
from copy import deepcopy
import hashlib
import re
from fastapi import APIRouter, HTTPException
from . import db, security, documents, resource_refs
from . import research_records as records
from . import memory_store

router=APIRouter()
DEFAULT={'enabled':True,'max_input_bytes':10000,'recent_messages':16,'history_input_bytes':16000,
         'auto_export':True,'auto_expand':True}
KINDS=memory_store.KINDS


def policy(pid):
    security.require_project(pid)
    return {**DEFAULT,**db.setting('memory_policy:'+pid,{})}


def validate_policy(value):
    if not isinstance(value,dict) or set(value)!=set(DEFAULT) or type(value['enabled']) is not bool:raise HTTPException(422,'记忆策略字段无效')
    for key in ('auto_export','auto_expand'):
        if type(value[key]) is not bool:raise HTTPException(422,'记忆自动化开关无效：'+key)
    for key,lo,hi in (('max_input_bytes',1000,32000),('recent_messages',4,80),('history_input_bytes',2000,64000)):
        if type(value[key]) is not int or not lo<=value[key]<=hi:raise HTTPException(422,'记忆参数超范围：'+key)


def _entries(pid,*,include_episodes=True):
    security.require_project(pid)
    return [{**row,'data':db.loads(row['data'],{})} for row in db.rows(
        "SELECT * FROM studio_records WHERE project_id=? AND kind='note' AND deleted_at IS NULL "
        "AND json_extract(data,'$.memory_kind') IS NOT NULL "+
        ("" if include_episodes else "AND json_extract(data,'$.memory_kind')!='episode' ")+
        "ORDER BY updated_at DESC,id",(pid,))]


def state(pid,row,remote=False):
    data=row['data']
    if not memory_store.valid(data):return 'invalid'
    if data.get('memory_state')=='candidate':return 'candidate'
    if data.get('memory_state')!='active':return 'superseded'
    from .memory_learning import applicability
    if data.get('schema')=='memory.item.v3' or data.get('memory_kind') in ('episode','procedural_experience'):
        availability=applicability(pid,row)
        if availability not in ('applicable','scope_mismatch'):return availability
    for sid,rid in data.get('section_versions',{}).items():
        sec=db.one("SELECT current_revision_id,state FROM sections WHERE id=? AND project_id=?",(sid,pid))
        if not sec or sec['state']=='archived' or sec['current_revision_id']!=rid:return 'stale'
    try:
        if not resource_refs.validate(pid,data.get('source_refs',[]),allow_stale=True,remote=remote):return 'stale'
        # The canonical record relation graph also contains inferred links and
        # legacy file_ids; checking only the inline list can lose that lineage.
        resource_refs.version_of(pid,'note',row['id'],remote=remote)
        if remote:
            from .writing_agent.provenance import revision_permissions
            for rid in data.get('section_versions',{}).values():revision_permissions(pid,rid)
    except HTTPException:return 'unavailable'
    return 'current'


@db.read_session()
def view(pid,offset=0,limit=100,kind_filter="all"):
    if type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=100:raise HTTPException(422,'记忆分页范围无效')
    security.require_project(pid)
    where="project_id=? AND kind='note' AND deleted_at IS NULL AND json_extract(data,'$.memory_kind') IS NOT NULL"
    if kind_filter not in {'all',*KINDS}:raise HTTPException(422,'记忆类型筛选无效')
    args=[pid]
    if kind_filter!='all':where+=" AND json_extract(data,'$.memory_kind')=?";args.append(kind_filter)
    total=db.one('SELECT COUNT(*) n FROM studio_records WHERE '+where,args)['n']
    entries=db.rows('SELECT * FROM studio_records WHERE '+where+' ORDER BY updated_at DESC,id LIMIT ? OFFSET ?',(*args,limit,offset))
    rows=[]
    ids=[row['id'] for row in entries]
    topics={row['record_id']:row['topic'] for row in db.rows('SELECT record_id,topic FROM memory_metadata WHERE project_id=? AND record_id IN ('+','.join('?' for _ in ids)+')',[pid,*ids])} if ids else {}
    for raw in entries:
        row={**raw,'data':db.loads(raw['data'],{})};current=state(pid,row)
        rows.append({'id':row['id'],'revision':row['revision'],'data':{**row['data'],'topic':topics.get(row['id'],row['data'].get('topic',row['data'].get('memory_kind')))},'state':current})
    # Only author identities participate in author conflicts; never hydrate episode history.
    subjects={}
    for raw in db.rows("SELECT id,data,revision FROM studio_records WHERE project_id=? AND kind='note' AND deleted_at IS NULL AND json_extract(data,'$.memory_kind')='author_decision' AND json_extract(data,'$.memory_state')='active'",(pid,)):
        row={**raw,'data':db.loads(raw['data'],{})};subjects.setdefault(memory_store.conflict_key(row['data']),[]).append(row)
    conflicts=[]
    for key,group in subjects.items():
        if len(group)<2:continue
        ids=[r['id'] for r in group if state(pid,r)=='current']
        if len(ids)>1:conflicts.append({'subject':key[2],'scope':{'kind':key[0],'id':key[1],'message_id':key[3]},'memory_ids':ids,'state':'unresolved'})
    return {'policy':policy(pid),'entries':rows,'conflicts':conflicts,'offset':offset,'limit':limit,'total':total,
            'watermark':memory_store.watermark(pid),'protocol':memory_store.PROTOCOL,
            'derivations':db.rows('SELECT state,COUNT(*) AS count FROM memory_derivations WHERE project_id=? GROUP BY state',(pid,))}


@router.get('/projects/{pid}/memory')
def get_memory(pid,offset:int=0,limit:int=100):return view(pid,offset,limit)


@router.get('/projects/{pid}/context-preview')
@db.read_session()
def preview_context(pid,section_id:str):
    sec=security.require_section(section_id)
    if sec['project_id']!=pid:raise HTTPException(404,'章节不属于项目')
    from .writing_continuity import collect
    from .source_payload import token_upper_bound
    from . import provider
    data,manifest,_=collect(pid,section_id)
    cfg=provider.config();inputs=token_upper_bound(data['continuity']['policy'],db.dumps(data))
    reserve=int(cfg.get('max_output_tokens',8192));limit=int(cfg.get('context_limit',100000))
    return {'mode':policy_mode(pid),'paper_context':data['paper_context'],
            'input_fingerprint':memory_store.digest(data),'memory_watermark':memory_store.watermark(pid),
            'provided_section_ids':[r['section_id'] for r in data['related_sections']]+([section_id] if data.get('current_section_context') else []),
            'catalogue_section_ids':[r['section_id'] for r in data.get('section_catalogue',[])],
            'memory':data.get('project_memory',{'items':[],'bytes':0,'deferred':[]}),
            'input_upper_bound':inputs,'reserved_output':reserve,'context_limit':limit,'fits_continuity_layer':inputs+reserve<=limit,
            'scope':'衔接层与项目记忆的预览；实际写作还需加入规则、证据、技能和输出契约，以发送前预算为准'}


def policy_mode(pid):
    from .writing_flow import settings
    return settings(pid)['context_mode']


@router.put('/projects/{pid}/memory/policy')
@db.atomic
def put_policy(pid,body:dict):
    values={**policy(pid),**body};validate_policy(values)
    db.set_setting('memory_policy:'+pid,values);db.audit(pid,'memory_policy_saved',values)
    db.execute('INSERT INTO memory_events VALUES(?,?,?,?,?,?,?,?,?,?)',(memory_store.watermark(pid)+1,db.uid(),pid,None,0,'policy','local_author',db.uid(),db.dumps(values),db.now()))
    return values


@router.post('/projects/{pid}/memory')
@db.atomic
@memory_store.writer
def save_memory(pid,body:dict):
    security.require_project(pid)
    allowed={'id','expected_revision','kind','subject','text','source_refs','section_id','supersedes','priority',
             'action','scope','idempotency_key','candidate'}
    if set(body)-allowed:raise HTTPException(422,'记忆字段无效')
    if 'candidate' in body and type(body['candidate']) is not bool:raise HTTPException(422,'记忆候选标记无效')
    if body.get('action','save') not in ('save','restore','confirm'):raise HTTPException(422,'记忆操作无效')
    operation_key=body.get('idempotency_key')
    if operation_key is not None:
        if not isinstance(operation_key,str) or not 1<=len(operation_key)<=160:raise HTTPException(422,'记忆幂等键无效')
        prior=db.one('SELECT record_id,payload_json FROM memory_events WHERE project_id=? AND idempotency_key=?',(pid,'command:'+operation_key))
        if prior:
            saved=db.loads(prior['payload_json'],{})
            if saved.get('command_hash')!=memory_store.command_hash(body):raise HTTPException(409,'相同记忆操作编号提交了不同内容')
            return saved.get('result') or records.get(pid,prior['record_id'],'note')
    kind=body.get('kind');text=body.get('text');subject=body.get('subject','')
    if not isinstance(kind,str) or kind not in KINDS or not isinstance(text,str) or not 1<=len(text.strip())<=6000 or not isinstance(subject,str) or not 1<=len(subject.strip())<=200:raise HTTPException(422,'记忆类型、主题或内容无效')
    for key in ('id','section_id'):
        if body.get(key) is not None and (not isinstance(body[key],str) or not 1<=len(body[key])<=160):raise HTTPException(422,'记忆标识无效：'+key)
    if body.get('expected_revision') is not None and (type(body['expected_revision']) is not int or body['expected_revision']<1):raise HTTPException(422,'记忆版本无效')
    supersedes=body.get('supersedes',[])
    if not isinstance(supersedes,list) or len(supersedes)>20 or any(not isinstance(x,str) or not 1<=len(x)<=160 for x in supersedes) or len(set(supersedes))!=len(supersedes):raise HTTPException(422,'被替代记忆范围无效')
    identity=body.get('id');old=None
    if identity:
        old=records.get(pid,identity,'note')
        if not old['data'].get('memory_kind'):raise HTTPException(404,'记录不是项目记忆')
    priority=body.get('priority',old['data'].get('priority','normal') if old else 'normal')
    if priority not in ('required','preferred','normal'):raise HTTPException(422,'记忆优先级无效')
    refs=deepcopy(body.get('source_refs',old['data'].get('source_refs',[]) if old else []))
    from .memory_learning import _INTERNAL
    reference_limit=500 if kind=='episode' and _INTERNAL.get() else 30
    if not isinstance(refs,list) or len(refs)>reference_limit:raise HTTPException(422,'记忆来源范围无效')
    old_bindings=deepcopy(old['data'].get('binding_source_refs',[])) if old else []
    bindings=deepcopy(old_bindings)
    versions=deepcopy(old['data'].get('section_versions',{})) if old else {};sid=body.get('section_id')
    if 'section_id' in body:
        refs=[ref for ref in refs if ref not in old_bindings];versions={};bindings=[]
    if sid:
        section=security.require_section(sid)
        if section['project_id']!=pid:raise HTTPException(404,'记忆章节不属于项目')
        if section['state']=='archived':raise HTTPException(409,'记忆不能重新关联已归档章节')
        if not section['current_revision_id']:raise HTTPException(422,'章节尚无正文')
        versions={sid:section['current_revision_id']}
        ref=resource_refs.make(pid,'revision',section['current_revision_id'])
        if ref not in refs:refs=[*refs,ref]
        bindings=[ref]
    resource_refs.validate(pid,refs)
    if identity and any(ref.get('type')=='note' and ref.get('id')==identity for ref in refs):raise HTTPException(422,'记忆不能将自身作为来源')
    if kind=='chapter_navigation' and not versions:raise HTTPException(422,'章节导航须绑定正文版本')
    from .memory_learning import NEW_KINDS,_INTERNAL
    if kind in NEW_KINDS and not _INTERNAL.get() and body.get('action') in ('restore','confirm'):
        raise HTTPException(409,'经历与操作经验须通过验证服务发布，不能伪装为作者确认')
    status=old['data'].get('memory_state','active') if old else 'candidate' if kind in NEW_KINDS and not _INTERNAL.get() else 'active'
    if body.get('candidate') is True:status='candidate'
    if body.get('action') in ('restore','confirm'):status='active'
    scope=body.get('scope',deepcopy(old['data'].get('scope',{'kind':'project'})) if old else {'kind':'project'})
    if not isinstance(scope,dict):raise HTTPException(422,'记忆作用域无效')
    if scope.get('kind')=='section':
        section=security.require_section(scope.get('id'))
        if section['project_id']!=pid:raise HTTPException(404,'记忆作用域不属于项目')
        if section['state']=='archived':raise HTTPException(409,'记忆作用域章节已归档，请重新选择')
    elif scope.get('kind')=='conversation':
        records.get(pid,scope.get('id'),'conversation')
        if scope.get('message_id'):
            message=records.get(pid,scope['message_id'],'message')
            if message['owner_id']!=scope['id']:raise HTTPException(422,'临时记忆消息不属于当前会话')
    elif scope.get('kind')=='task':
        if not db.one('SELECT id FROM tasks WHERE id=? AND project_id=?',(scope.get('id'),pid)):raise HTTPException(404,'记忆作用域不属于项目')
    data={'title':'记忆：'+subject.strip(),'text':text.strip(),'memory_kind':kind,'subject':subject.strip(),
          'memory_state':status,'source_refs':refs,'binding_source_refs':bindings,'section_versions':versions,
          'scope':scope,'confirmation':'candidate' if status=='candidate' else 'system_observation' if kind in NEW_KINDS else 'explicit_author',
          'priority':priority,'selection_version':'task_relevant_v2',
          'classification':__import__('app.memory_learning',fromlist=['classification']).classification(kind),
          'use_for_writing':False,'evidence':False}
    from .memory_learning import METADATA
    if old:
        data={**{key:deepcopy(old['data'][key]) for key in METADATA if key in old['data']},**data}
    if old and 'binding_source_refs' not in old['data']:
        # Normalize legacy association edges before applying provenance guards.
        old={**old,'data':{**old['data'],'binding_source_refs':old_bindings}}
    memory_store.protect('note',data,old)
    duplicate=None
    if not identity and kind not in NEW_KINDS:
        candidates=db.rows("SELECT * FROM studio_records WHERE project_id=? AND kind='note' AND deleted_at IS NULL AND json_extract(data,'$.memory_kind')=? AND json_extract(data,'$.subject')=? AND json_extract(data,'$.memory_state')='active' AND COALESCE(json_extract(data,'$.scope.kind'),'project')=? AND COALESCE(json_extract(data,'$.scope.id'),'')=?",(pid,kind,subject.strip(),scope['kind'],scope.get('id','')))
        for raw in candidates:
            candidate={**raw,'data':db.loads(raw['data'],{})}
            if all(candidate['data'].get(key,default)==data.get(key,default) for key,default in [('scope',{'kind':'project'}),('text',''),('source_refs',[]),('section_versions',{}),('priority','normal'),('binding_source_refs',[])]):
                duplicate=candidate;break
    result=duplicate or records.save(pid,'note',data,identity=identity,expected_revision=body.get('expected_revision'))
    for previous in supersedes:
        if duplicate and previous==result['id']:continue
        old=records.get(pid,previous,'note')
        if previous==result['id'] or not old['data'].get('memory_kind'):raise HTTPException(422,'不能替代当前记忆或普通随记')
        records.save(pid,'note',{**old['data'],'memory_state':'superseded','superseded_by':result['id']},identity=previous,expected_revision=old['revision'])
    if operation_key:
        db.execute('INSERT INTO memory_events VALUES(?,?,?,?,?,?,?,?,?,?)',
                   (memory_store.watermark(pid)+1,db.uid(),pid,result['id'],result['revision'],'command','local_author','command:'+operation_key,
                    db.dumps({'command_hash':memory_store.command_hash(body),'result':result}),db.now()))
    db.audit(pid,'project_memory_saved',{'id':result['id'],'revision':result['revision'],'kind':kind})
    return result


@router.post('/projects/{pid}/memory/derive')
def derive_memory(pid,body:dict):
    security.require_project(pid)
    if set(body)-{'limit','retry_failed'} or type(body.get('limit',32)) is not int or not 1<=body.get('limit',32)<=100 or type(body.get('retry_failed',False)) is not bool:
        raise HTTPException(422,'记忆整理参数无效')
    if body.get('retry_failed'):
        db.execute("UPDATE memory_derivations SET state='queued',lease_epoch=lease_epoch+1,error=NULL WHERE project_id=? AND state='failed'",(pid,))
    return memory_store.derive(pid,body.get('limit',32))


@router.get('/projects/{pid}/memory/events')
def memory_events(pid,after:int=0,limit:int=100):
    security.require_project(pid)
    if after<0 or not 1<=limit<=200:raise HTTPException(422,'记忆事件分页无效')
    rows=db.rows('SELECT * FROM memory_events WHERE project_id=? AND sequence>? ORDER BY sequence LIMIT ?',(pid,after,limit))
    return {'items':[{**r,'payload':db.loads(r['payload_json'],{})} for r in rows],'watermark':memory_store.watermark(pid)}


@router.post('/projects/{pid}/memory/migrate-understanding')
def migrate_understanding(pid,body:dict):
    if set(body)-{'apply'} or type(body.get('apply',False)) is not bool:raise HTTPException(422,'迁移参数无效')
    from .memory_migration import review
    return review(pid,body.get('apply',False))


@router.get('/projects/{pid}/memory/artifacts')
def memory_artifacts(pid,kind:str='',offset:int=0,limit:int=50):
    security.require_project(pid)
    if offset<0 or not 1<=limit<=100:raise HTTPException(422,'记忆卡分页无效')
    where='project_id=?';args=[pid]
    if kind:where+=' AND source_kind=?';args.append(kind)
    rows=db.rows('SELECT id,source_kind,source_id,source_version,representation,state,created_at FROM context_artifacts WHERE '+where+' ORDER BY created_at DESC,id LIMIT ? OFFSET ?',[*args,limit,offset])
    return {'items':rows,'offset':offset,'limit':limit}


@router.get('/projects/{pid}/memory/artifacts/{identity}')
def memory_artifact(pid,identity):
    security.require_project(pid)
    row=db.one('SELECT * FROM context_artifacts WHERE id=? AND project_id=?',(identity,pid))
    if not row:raise HTTPException(404,'记忆卡不存在或不属于项目')
    resource_refs.validate(pid,db.loads(row['source_refs_json'],[]),remote=True)
    return {**row,'content':db.loads(security.read_blob(row['artifact_blob']).decode())}


@router.post('/projects/{pid}/memory/{identity}/export')
def export_memory_file(pid,identity,body:dict):
    """材料化成 md 或 json 分片文件，供直接打开或再次导入。"""
    from . import memory_files
    security.require_project(pid)
    representation=body.get('representation','md')
    row=db.one('SELECT * FROM studio_records WHERE id=? AND project_id=? AND deleted_at IS NULL',(identity,pid))
    if not row:raise HTTPException(404,'记忆不存在或已移除')
    data=db.loads(row['data'],{})
    if not memory_store.valid(data):raise HTTPException(409,'记忆结构无效，不能导出')
    if state(pid,{**row,'data':data})!='current':raise HTTPException(409,'记忆或其来源已变化，请先处理后再导出')
    return memory_files.export_memory(pid,{'id':row['id'],'revision':row['revision'],'kind':data['memory_kind'],
        'subject':data['subject'],'text':data['text'],'priority':data.get('priority','normal'),
        'scope':data.get('scope',{'kind':'project'}),'classification':data.get('classification'),
        'section_versions':data.get('section_versions',{}),'source_refs':data.get('source_refs',[])},representation=representation)


@router.get('/projects/{pid}/memory-files')
def list_memory_files(pid,memory_id:str=''):
    from . import memory_files
    security.require_project(pid)
    return {'items':memory_files.files(pid,memory_id)}


@router.post('/projects/{pid}/memory-files/export')
def export_memory_catalogue(pid,body:dict):
    """把当前有效记忆整体导出为目录加逐条文件，用于按需读取而非整段塞入。"""
    from . import memory_files
    security.require_project(pid)
    return memory_files.export_project(pid,representation=body.get('representation','md'))


@router.get('/projects/{pid}/memory-files/read')
def read_memory_file(pid,path:str,line_start:int=1,line_end:int=0):
    from . import memory_files
    security.require_project(pid)
    return memory_files.read_file(pid,path,start=line_start,end=line_end or None)


@router.post('/projects/{pid}/memory-files/import')
def import_memory_file(pid,body:dict):
    from . import memory_files
    security.require_project(pid)
    path=body.get('path')
    if not isinstance(path,str) or not path.strip():raise HTTPException(422,'请指定要导入的记忆文件')
    kind=body.get('kind','author_decision')
    if kind not in memory_store.KINDS:raise HTTPException(422,'记忆类型无效')
    return memory_files.import_file(pid,path,kind=kind,priority=body.get('priority','normal'),
        scope=body.get('scope'),section_id=body.get('section_id'),dry_run=bool(body.get('dry_run')))


@router.get('/projects/{pid}/memory/{identity}/expand')
def expand_memory(pid,identity):
    """按句柄取回未进入预算的记忆全文，供读取工具或界面展开。"""
    security.require_project(pid)
    row=db.one('SELECT * FROM studio_records WHERE id=? AND project_id=? AND deleted_at IS NULL',(identity,pid))
    if not row:raise HTTPException(404,'记忆不存在或已移除')
    data=db.loads(row['data'],{})
    if not memory_store.valid(data):raise HTTPException(409,{'code':'MEMORY_INVALID','message':'记忆结构无效'})
    if state(pid,{**row,'data':data})!='current':
        raise HTTPException(409,{'code':'MEMORY_STALE','message':'记忆或其来源已变化，不能作为当前上下文'})
    from . import memory_files
    return {'memory_id':row['id'],'revision':row['revision'],'kind':data['memory_kind'],
            'subject':data['subject'],'text':data['text'],'priority':data.get('priority','normal'),
            'scope':data.get('scope',{'kind':'project'}),'source_refs':data.get('source_refs',[]),
            **{key:deepcopy(data[key]) for key in ('classification','applicability','validation','review_after','lifecycle') if key in data},
            'evidence':False,'shards':len(memory_files.split(data['text'])),
            'notice':'展开内容须按类型和适用条件理解；不是研究证据，也不授予额外权限'}


@router.get('/projects/{pid}/context-bundles')
def context_bundles(pid,task_id:str='',limit:int=50,before:int=0):
    security.require_project(pid)
    if not 1<=limit<=100 or before<0:raise HTTPException(422,'上下文记录分页无效')
    where='project_id=?';args=[pid]
    if task_id:where+=' AND task_id=?';args.append(task_id)
    total=db.one('SELECT COUNT(*) n FROM context_bundles WHERE '+where,args)['n']
    if before:where+=' AND rowid<?';args.append(before)
    rows=db.rows('SELECT rowid AS sequence,id,task_id,stage,parent_id,memory_watermark,input_hash,wire_hash,state,created_at FROM context_bundles WHERE '+where+' ORDER BY rowid DESC LIMIT ?',[*args,limit])
    return {'items':rows,'next_cursor':rows[-1]['sequence'] if len(rows)==limit else None,'total':total}


@router.get('/projects/{pid}/context-bundles/{identity}')
def context_bundle(pid,identity):
    security.require_project(pid)
    row=db.one('SELECT * FROM context_bundles WHERE id=? AND project_id=?',(identity,pid))
    if not row:raise HTTPException(404,'上下文记录不存在或不属于项目')
    packet=db.loads(security.read_blob(row['manifest_blob']).decode())
    value=db.loads(security.read_blob(packet['memory_blob']).decode()) if packet.get('memory_blob') else packet.get('memory') or {'items':[]}
    packet={**packet,'memory':value};authorized=True;reason=None;reusable=True
    try:
        resource_refs.validate(pid,[ref for item in value.get('items',[]) for ref in item.get('source_refs',[])],remote=True,allow_stale=True)
    except HTTPException as error:authorized=False;reason=str(error.detail)
    try:validate_context(pid,value)
    except HTTPException as error:reusable=False;reason=reason or str(error.detail)
    return {**row,'memory':value if authorized else {'items':[],'notice':reason},
            'packet':packet if authorized else None,
            'wire':db.loads(security.read_blob(row['wire_blob']).decode()) if authorized and row['wire_blob'] else None,
            'available_for_reuse':reusable and row['state']!='invalidated','unavailable_reason':reason,
            'model_adherence':'not_assessed'}


@router.post('/projects/{pid}/memory/rebase-task/{task_id}')
def rebase_task_memory(pid,task_id,body:dict):
    if set(body)-{'apply','expected_watermark'} or type(body.get('apply',False)) is not bool:raise HTTPException(422,'上下文更新参数无效')
    if body.get('apply') and type(body.get('expected_watermark')) is not int:raise HTTPException(422,'请先预览并提供整数记忆水位')
    from .memory_rebase import rebase
    return rebase(pid,task_id,apply=body.get('apply',False),expected_watermark=body.get('expected_watermark'))


@router.delete('/projects/{pid}/memory/{identity}')
def remove(pid,identity,expected_revision:int):
    row=records.get(pid,identity,'note')
    if not row['data'].get('memory_kind'):raise HTTPException(404,'记录不是项目记忆')
    return records.remove(pid,identity,expected_revision)


def chapter_navigation(section,revision,limit=900,query=''):
    """Extract whole author-written paragraphs; never invent a semantic summary."""
    from .context_compression import chapter
    if not section.get('project_id') and not db.one('SELECT id FROM sections WHERE id=?',(section.get('id'),)):
        return _legacy_chapter_navigation(section,revision,limit)
    return chapter(section,revision,budget=limit,query=query)


def _legacy_chapter_navigation(section,revision,limit=900):
    blocks=[(i,n.get('attrs',{}).get('nodeId'),documents.plain(n).strip())
            for i,n in enumerate(db.loads(revision['document'],{}).get('content',[]))
            if n['type'] in ('paragraph','heading') and documents.plain(n).strip()]
    chosen=[];remaining=limit
    ranked=sorted(blocks,key=lambda row:(not bool(re.search(r'\d|结论|局限|范围|定义',row[2])),row[0]))
    for index,node_id,text in ranked:
        if len(text)<=remaining:chosen.append((index,node_id,text));remaining-=len(text)
    chosen.sort()
    return {'section_id':section['id'],'revision_id':revision['id'],'title':section['title'],
            'extracts':[{'paragraph_index':i,'node_id':n,'text':t} for i,n,t in chosen],
            'scope':'selected_whole_paragraphs','evidence':False,'complete':len(chosen)==len(blocks),
            'content_hash':hashlib.sha256(revision['text'].encode()).hexdigest(),
            'notice':'原文选段导航；未选段落没有提供，不代表语义摘要完整或事实已核验'}


@router.post('/projects/{pid}/memory/rebuild-chapters')
@db.atomic
def rebuild(pid):
    security.require_project(pid);saved=[]
    for sec in db.rows("SELECT * FROM sections WHERE project_id=? AND state!='archived'",(pid,)):
        revision=documents.current(sec)
        if not revision:continue
        nav=chapter_navigation(sec,revision)
        text='\n'.join(x['text'] for x in nav['extracts'])
        if not text:continue
        old=[x['id'] for x in _entries(pid) if x['data'].get('memory_kind')=='chapter_navigation' and sec['id'] in x['data'].get('section_versions',{}) and state(pid,x)!='current' and x['data'].get('memory_state')=='active']
        saved.append(save_memory(pid,{'kind':'chapter_navigation','subject':sec['title'],'text':text,'section_id':sec['id'],'supersedes':old})['id'])
    return {'memory_ids':saved,'method':'extractive_whole_paragraphs','model_calls':0}


@db.atomic
def snapshot(pid,compact=False):
    settings=policy(pid);validate_policy(settings)
    memory_store.backfill(pid,_entries(pid,include_episodes=False))
    for attempt in range(3):
        before=memory_store.watermark(pid);entries=[]
        if settings['enabled']:
            for row in _entries(pid,include_episodes=False):
                current=state(pid,row)
                if current!='current' and not (current in ('stale','unavailable','invalid') and row['data'].get('priority')=='required'):continue
                data=deepcopy(row['data']);raw=db.dumps(data).encode()
                entries.append({'id':row['id'],'revision':row['revision'],'blob':security.put_blob(raw),
                                'hash':hashlib.sha256(raw).hexdigest(),'priority':data.get('priority','normal'),
                                'section_ids':list(data.get('section_versions',{})) if isinstance(data.get('section_versions',{}),dict) else [],'scope':data.get('scope',{'kind':'project'}),
                                'subject':data.get('subject',''),'memory_kind':data.get('memory_kind')})
        if before==memory_store.watermark(pid):
            from .memory_learning import policy as learning_policy,VERSION as learning_version
            result={'policy':settings,'entries':entries,'protocol':memory_store.PROTOCOL,'watermark':before,
                    'learning_protocol':learning_version,'learning_policy':learning_policy(pid),
                    'learning_topics':__import__('app.memory_topics',fromlist=['snapshot']).snapshot(pid),
                    'learning_model_assessments':__import__('app.memory_model_strategy',fromlist=['snapshot']).snapshot(pid)}
            if compact and len(entries)>128:
                result.update(catalog_blob=security.put_blob(db.dumps(entries).encode()),entry_count=len(entries),entries=[])
            return result
    raise HTTPException(409,{'code':'MEMORY_SNAPSHOT_CHANGED','message':'记忆在冻结期间持续变化，请重新准备上下文'})


def snapshot_entries(snap):
    entries=db.loads(security.read_blob(snap['catalog_blob']).decode()) if snap.get('catalog_blob') else snap.get('entries',[])
    if not isinstance(entries,list):raise HTTPException(409,'记忆冻结目录损坏')
    return entries


def task_snapshot(pid):
    result=snapshot(pid)
    if len(result['entries'])>128:
        result={**result,'catalog_blob':security.put_blob(db.dumps(result['entries']).encode()),
                'entry_count':len(result['entries']),'entries':[]}
    return result


@db.read_session()
def context(pid,snap,query='',section_id=None,v2=False,task=None,conversation_id=None):
    if not snap or not snap['policy']['enabled']:return {'items':[],'deferred':[],'bytes':0,'evidence':False}
    rows=[];deferred=[]
    words=set(re.findall(r'[a-z0-9_]+|[\u4e00-\u9fff]{2}',query.lower()))
    candidates=snapshot_entries(snap)
    matching=memory_store.matches(pid,query) if v2 and words else None
    for ref in candidates:
        scope_bound=isinstance(ref.get('scope'),dict) and ref['scope'].get('kind')!='project' and memory_store.applicable(ref,section_id,task,conversation_id)
        if matching is not None and 'memory_kind' in ref and ref.get('memory_kind')!='author_decision' and not scope_bound and ref.get('priority')!='required' and section_id not in ref.get('section_ids',[]) and ref['id'] not in matching:
            deferred.append({'id':ref['id'],'reason':'unrelated'});continue
        try:
            raw=security.read_blob(ref['blob'])
            if hashlib.sha256(raw).hexdigest()!=ref['hash']:raise HTTPException(409,'记忆快照损坏')
            data=db.loads(raw.decode())
            required=data.get('priority')=='required'
            if not memory_store.valid(data):
                if required:raise HTTPException(409,{'code':'REQUIRED_MEMORY_INVALID','message':'必需记忆结构无效，请复查后继续','memory_id':ref['id']})
                deferred.append({'id':ref['id'],'reason':'invalid'});continue
            if not memory_store.applicable(data,section_id,task,conversation_id):continue
            if data.get('memory_kind')=='episode' or data.get('memory_kind')=='procedural_experience' and not snap.get('learning_policy',{}).get('enabled',True):continue
            from .memory_learning import applicability
            from .memory_access import decide
            access_row={**ref,'project_id':pid,'data':data}
            if not decide(pid,access_row,task=task,section_id=section_id,conversation_id=conversation_id,remote=True).allowed:
                deferred.append({'id':ref['id'],'reason':'learning_not_applicable'});continue
            row=records.get(pid,ref['id'],'note')
            if row['revision']!=ref['revision'] or state(pid,row,True)!='current':
                if required:raise HTTPException(409,{'code':'REQUIRED_MEMORY_CHANGED','message':'必需记忆或来源已变化，请重新准备受影响上下文','memory_id':ref['id']})
                deferred.append({'id':ref['id'],'reason':'stale_or_unavailable'});continue
            related=(5 if section_id in data.get('section_versions',{}) else 0)+sum(word in data['subject'].lower()+' '+data['text'].lower() for word in words)
            if data.get('scope',{}).get('kind')!='project':related+=5
            score=(10 if data['memory_kind']=='author_decision' else 0)+related
            if matching is not None and ref['id'] in matching:score+=1
            score+=(10000 if required else 1000 if data.get('priority')=='preferred' and related else 0)
            rows.append((score,ref,data))
        except HTTPException as error:
            if error.status_code!=404:raise
            if ref.get('priority')=='required' or data.get('priority')=='required':raise HTTPException(409,{'code':'REQUIRED_MEMORY_DELETED','message':'必需记忆已移除，请重新准备受影响上下文','memory_id':ref['id']})
            deferred.append({'id':ref['id'],'reason':'deleted'})
    rows.sort(key=lambda r:(-r[0],r[1]['id']));items=[];used=0;subjects={}
    for _,ref,data in rows:
        if data['memory_kind']=='author_decision':subjects.setdefault(memory_store.conflict_key(data),[]).append(ref['id'])
    by_id={ref['id']:(ref,data) for _,ref,data in rows}
    def item(ref,data):
        return {'id':ref['id'],'revision':ref['revision'],'kind':data['memory_kind'],'subject':data['subject'],
              'text':data['text'],'classification':data['classification'],'section_versions':data.get('section_versions',{}),
              'source_refs':data.get('source_refs',[]),'evidence':False,'priority':data.get('priority','normal'),
              'scope':data.get('scope',{'kind':'project'}),
               **{key:deepcopy(data[key]) for key in ('schema','applicability','validation','review_after','lifecycle') if key in data},
              'selection_reason':'required' if data.get('priority')=='required' else 'task_relevance' if v2 else 'legacy'}
    handled=set()
    for score,ref,data in rows:
        if ref['id'] in handled:continue
        conflict=subjects.get(memory_store.conflict_key(data),[]) if data['memory_kind']=='author_decision' else []
        # A budget must never silently choose one side of an unresolved decision.
        group=[item(*by_id[identity]) for identity in conflict] if len(conflict)>1 else [item(ref,data)]
        handled.update(x['id'] for x in group)
        required=any(x['priority']=='required' for x in group)
        if required and len(conflict)>1:raise HTTPException(409,{'code':'REQUIRED_MEMORY_CONFLICT','message':'适用的必需作者决定存在冲突，请明确替代关系','memory_ids':conflict})
        if v2 and not required and score<=0:
            deferred.extend({'id':x['id'],'reason':'unrelated'} for x in group);continue
        size=sum(len(db.dumps(x).encode()) for x in group)
        if used+size>snap['policy']['max_input_bytes']:
            if required:
                # Required memory cannot be silently dropped or trimmed; the
                # caller must reduce scope first. Report the offending handles
                # so the author can raise the budget or narrow the requirement
                # instead of guessing which entry overflowed.
                raise HTTPException(409,{'code':'REQUIRED_MEMORY_BUDGET_EXCEEDED',
                    'message':'必需记忆及冲突组超过上下文预算',
                    'memory_ids':[x['id'] for x in group],
                    'needed_bytes':used+size,'max_input_bytes':snap['policy']['max_input_bytes'],
                    'next_action':'提高项目记忆预算，或将这条必需要求收窄到具体章节后再试'})
            # A dropped item used to leave only a reason code behind. Keep a
            # one-line handle instead, so the reader can expand the exact text
            # later rather than losing the requirement entirely.
            for x in group:
                deferred.append({'id':x['id'],'reason':'memory_conflict_budget' if len(conflict)>1 else 'memory_budget',
                                 'subject':x['subject'],'kind':x['kind'],'chars':len(x['text']),'score':score,
                                 'priority':x['priority'],'expand':'memory:'+x['id']})
            continue
        items.extend(group);used+=size
    auto_shards=[];exported=0
    policy=snap['policy']
    if policy.get('auto_export') or policy.get('auto_expand'):
        auto_shards,exported=_materialise(pid,deferred,by_id,policy,used)
        used+=sum(len(db.dumps(row).encode()) for row in auto_shards)
    return {'items':items,'deferred':deferred,'bytes':used,'evidence':False,'watermark':snap.get('watermark',0),
            'protocol':snap.get('protocol','legacy'),'learning_protocol':snap.get('learning_protocol'),'selection_hash':memory_store.digest(items),
            'conflicts':[{'subject':s[2],'scope':{'kind':s[0],'id':s[1],'message_id':s[3]},'memory_ids':ids} for s,ids in subjects.items() if len(ids)>1],
            'expandable':[row for row in deferred if row.get('expand')],
            'auto_shards':auto_shards,'auto_exported':exported,
            'budget':{'max_input_bytes':policy['max_input_bytes'],'used':used},
            'policy':'记忆仅为作者意图、待解问题或原文导航；不证明研究事实，冲突不得自行选择覆盖'}


def _excerpt(text,remaining):
    """Take the leading part of a memory that still fits the remaining budget."""
    from . import memory_files
    if remaining<=600 or not text:return None
    # UTF-8 Chinese costs about three bytes per character, so a byte budget has
    # to be converted before choosing a cut point.
    limit=max(120,min(memory_files.SHARD_CHARS,remaining//3))
    pieces=memory_files.split(text,limit=limit)
    if not pieces:return None
    head=pieces[0]['text'].rstrip()
    while head and len(db.dumps(head).encode())>remaining:
        if len(head)<=120:return None
        head=head[:max(120,int(len(head)*0.7))].rstrip()
    if not head:return None
    return {'text':head,'shards':len(pieces),'chars':len(head),'complete':head==text.strip()}


def _materialise(pid,deferred,by_id,policy,used):
    """Auto-write deferred memory to files and auto-load the most relevant excerpt.

    Both steps exist so a task never depends on a person clicking export or
    reading a handle by hand. Files are cheap; an excerpt is charged against the
    same byte budget as a full entry.
    """
    from . import memory_files
    pending=[row for row in deferred if row.get('reason') in ('memory_budget','memory_conflict_budget') and row['id'] in by_id]
    pending.sort(key=lambda row:(-float(row.get('score') or 0),row['id']))
    exported=0
    if policy.get('auto_export'):
        for row in pending:
            ref,data=by_id[row['id']]
            try:
                manifest=memory_files.ensure(pid,{'id':ref['id'],'revision':ref['revision'],'kind':data['memory_kind'],
                    'subject':data['subject'],'text':data['text'],'priority':data.get('priority','normal'),
                    'scope':data.get('scope',{'kind':'project'}),'classification':data.get('classification'),
                    'section_versions':data.get('section_versions',{}),'source_refs':data.get('source_refs',[]),**{key:data[key] for key in ('applicability','validation','review_after','lifecycle') if key in data}})
            except Exception:
                # Materialising files is a convenience for the reader; a full
                # disk or a permission problem must not block writing itself.
                continue
            row['files']={'dir':manifest['path'],'manifest':manifest['manifest']}
            exported+=1
    if not policy.get('auto_expand'):return [],exported
    auto=[];remaining=policy['max_input_bytes']-used
    for row in pending:
        ref,data=by_id[row['id']]
        if float(row.get('score') or 0)<=0:continue
        # Reserve room for the wrapper fields before sizing the excerpt itself.
        excerpt=_excerpt(data['text'],remaining-600)
        if not excerpt or excerpt['complete']:continue
        entry={'id':ref['id'],'revision':ref['revision'],'kind':data['memory_kind'],'subject':data['subject'],
               'priority':data.get('priority','normal'),'scope':data.get('scope',{'kind':'project'}),
               'shard':'1/%d'%excerpt['shards'],'chars':excerpt['chars'],'total_chars':len(data['text']),
               'text':excerpt['text'],'excerpt':True,'evidence':False,
               'selection_reason':'auto_excerpt','expand':'memory:'+ref['id']}
        size=len(db.dumps(entry).encode())
        if size>remaining:
            # One retry with the exact remaining room; wrappers vary in length,
            # so the estimate above can still overshoot.
            excerpt=_excerpt(data['text'],max(600,remaining-(size-remaining)-200))
            if not excerpt or excerpt['complete']:continue
            entry.update({'shard':'1/%d'%excerpt['shards'],'chars':excerpt['chars'],'text':excerpt['text']})
            size=len(db.dumps(entry).encode())
        if size>remaining:continue
        auto.append(entry);remaining-=size
    return auto,exported


def task_context(pid,query='',section_id=None,task=None):
    if task is None:
        from .task_transitions import active_owner
        owner=active_owner()
        if owner and owner['project_id']==pid:task=db.one('SELECT * FROM tasks WHERE id=?',(owner['id'],))
    if task:
        if task['project_id']!=pid:raise HTTPException(404,'记忆任务不属于当前项目')
        body=db.loads(task.get('payload'),{}) if isinstance(task.get('payload'),str) else (task.get('payload') or {})
        if body.get('independent_regeneration') is True:
            return {'items':[],'deferred':[],'bytes':0,'evidence':False}
        from .ai_runtime.policy import frozen
        snap=frozen(task).get('memory')
    else:snap=snapshot(pid)
    from .optimization import enabled
    body=db.loads(task.get('payload'),{}) if task and isinstance(task.get('payload'),str) else (task or {}).get('payload',{}) or {}
    result=context(pid,snap,query,section_id,v2=bool(snap and snap.get('protocol')==memory_store.PROTOCOL) or enabled('memory',task),task=task,conversation_id=body.get('conversation_id'))
    if snap and snap.get('learning_protocol') and snap.get('policy',{}).get('enabled'):
        from .memory_topics import select as select_topics
        result['topic_navigation']=select_topics(pid,snap,query,task,max_bytes=max(0,snap['policy']['max_input_bytes']-result.get('bytes',0)))
        result['bytes']=result.get('bytes',0)+sum(len(db.dumps(row).encode()) for row in result['topic_navigation'])
    return result


def validate_context(pid,value):
    for topic in (value or {}).get('topic_navigation',[]):
        resource_refs.validate(pid,[topic['source_ref']],remote=True)
        from .knowledge_wiki import get_page
        get_page(pid,topic['page_id'],topic['version_id'],remote=True)
    for item in (value or {}).get('items',[]):
        row=records.get(pid,item['id'],'note')
        if row['revision']!=item['revision'] or state(pid,row,True)!='current':
            raise HTTPException(409,'已加载的项目记忆或其来源已变化，请重新准备上下文')
        for field in ('text','subject','source_refs','classification','priority','scope'):
            default={'scope':{'kind':'project'},'priority':'normal','source_refs':[]}.get(field)
            if field in item and item[field]!=row['data'].get(field,default):
                raise HTTPException(409,{'code':'MEMORY_CONTEXT_CONTENT_MISMATCH','message':'已加载记忆与权威版本内容或来源不一致','memory_id':item['id']})


def history_context(rows,pending_id,settings):
    """Keep complete turns and visible omissions; no silent last-40 truncation."""
    at=next((i for i,row in enumerate(rows) if row['id']==pending_id),None)
    if at is None:raise HTTPException(409,'当前消息不在对话历史中')
    rows=rows[:at+1]
    current_bytes=len(db.dumps({'id':rows[-1]['id'],'role':rows[-1]['data']['role'],'text':rows[-1]['data']['text']}).encode())
    # The history window is a soft budget for older turns. The current request
    # stays whole; admission and final-wire gates enforce actual model capacity.
    settings={**settings,'history_input_bytes':max(settings['history_input_bytes'],current_bytes)}
    selected=[];used=0;deferred=[]
    stopped=False
    for row in reversed(rows):
        value={'id':row['id'],'role':row['data']['role'],'text':row['data']['text']}
        size=len(db.dumps(value).encode())
        if not selected and size>settings['history_input_bytes']:raise HTTPException(422,'当前消息超过对话上下文预算')
        if stopped or len(selected)>=settings['recent_messages'] or used+size>settings['history_input_bytes']:
            stopped=True;deferred.append(row['id']);continue
        selected.append(value);used+=size
    selected.reverse()
    while len(selected)>1 and selected[0]['role']!='user':
        deferred.append(selected.pop(0)['id'])
    # Keep selected earlier complete user turns as attributed episodic memory.
    # This is exact text with message IDs, not an invented conversation summary.
    selected_ids={x['id'] for x in selected};episodes=[];episode_bytes=0
    for row in reversed(rows):
        if row['id'] in selected_ids or row['data']['role']!='user':continue
        episode={'message_id':row['id'],'role':'user','text':row['data']['text'],
                 'classification':'prior_user_request','evidence':False}
        size=len(db.dumps(episode).encode())
        if episode_bytes+size<=min(4000,max(0,settings['history_input_bytes']-sum(len(db.dumps(x).encode()) for x in selected))):
            episodes.append(episode);episode_bytes+=size
    episodes.reverse()
    return {'messages':selected,'history_scope':{'provided_message_ids':[x['id'] for x in selected],
            'omitted_message_ids':[x['id'] for x in rows if x['id'] not in {s['id'] for s in selected}],'complete':not deferred,'bytes':sum(len(db.dumps(x).encode()) for x in selected),
            'notice':'未提供消息仅可回查，不推定其内容；重要作者决定可单独保存为项目记忆'},
            'conversation_memory':{'episodes':episodes,'bytes':episode_bytes,'method':'whole_attributed_user_messages',
                 'notice':'早期用户请求的完整原话，不代表已执行、已确认或事实依据'}}
