"""Immutable task attempts with complete source dependencies, never factual proof."""
from fastapi import HTTPException
from . import db,security,resource_refs
from . import memory_learning as learning,memory_store,research_records as records

CAPTURE_KINDS={'write','write_paper','agent_step','deep_research','assistant','assistant_chat','agent_paper_review','write_paper_review'}
SNAPSHOT_VERSION='memory.attempt.v2'
TERMINAL={'succeeded','failed','cancelled','incomplete','budget_blocked','outcome_unknown'}


def captures(task):
    body=db.loads(task.get('payload'),{})
    return task['kind'] in CAPTURE_KINDS or task['kind']=='studio' and body.get('action')=='chat'


def _dependencies(task):
    body=db.loads(task.get('payload'),{}) or {};result=db.loads(task.get('result'),{}) or {}
    files=set();refs={};evidence_ids=set();source_ids=set();unit_ids=set();reference_ids=set();revision_ids=set()
    manifests=[body,result,result.get('manifest',{}),*[item.get('manifest',{}) for item in result.get('paper_sections',[]) if isinstance(item,dict)]]
    from .memory_sources import inputs
    compact,legacy_ids=inputs(task)
    where='task_id=?';args=[task['id']]
    if legacy_ids is not None:
        if legacy_ids:where+=' AND id IN ('+','.join('?' for _ in legacy_ids)+')';args.extend(legacy_ids)
        else:where+=' AND 0'
    if legacy_ids is None or legacy_ids:
        for run in db.rows("SELECT json_extract(manifest,'$.file_ids') file_ids,json_extract(manifest,'$.resource_refs') resource_refs,json_extract(manifest,'$.knowledge_refs') knowledge_refs,json_extract(manifest,'$.evidence_versions') evidence_versions FROM generation_runs WHERE "+where+' AND json_valid(manifest)',args):
            manifests.append({key:db.loads(value,{}) if key=='evidence_versions' else db.loads(value,[]) for key,value in run.items()})
        if db.one('SELECT id FROM generation_runs WHERE '+where+' AND NOT json_valid(manifest) LIMIT 1',args):raise HTTPException(409,'历史请求缺少有效来源清单，暂不进行经验回放')
    manifests.extend(compact)
    native=db.one('SELECT s.base_versions_json FROM writing_sessions s JOIN writing_steps st ON st.session_id=s.id WHERE st.task_id=?',(task['id'],))
    if native:manifests.append(db.loads(native['base_versions_json'],{}))
    for manifest in manifests:
        if not isinstance(manifest,dict):continue
        files.update(fid for fid in manifest.get('file_ids',[]) if isinstance(fid,str))
        for ref in [*manifest.get('source_refs',[]),*manifest.get('resource_refs',[]),*manifest.get('knowledge_refs',[]),*manifest.get('product_refs',[])]:
            if isinstance(ref,dict) and {'type','id','version'}<=set(ref):refs[(ref['type'],ref['id'])]=ref
        evidence_ids.update(manifest.get('evidence_versions',{}) or {})
        source_ids.update(manifest.get('source_ids',[]) or [])
        unit_ids.update(manifest.get('knowledge_unit_versions',{}) or {})
        reference_ids.update(manifest.get('reference_versions',{}) or {})
        revision_ids.update((manifest.get('related_revisions') or {}).values())
    for kind,identities in (('evidence',evidence_ids),('source',source_ids),('unit',unit_ids),('reference',reference_ids),('revision',revision_ids)):
        for identity in sorted(identities):
            typ=kind;key=identity
            if kind=='source' and identity.startswith('unit:'):typ='unit';key=identity[5:]
            ref=resource_refs.make(task['project_id'],typ,key);refs[(typ,key)]=ref
    for field,kind in (('note_ids','note'),('asset_ids','asset')):
        for identity in body.get(field,[]) or []:
            ref=resource_refs.make(task['project_id'],kind,identity);refs[(kind,identity)]=ref
    for key,kind in (('message_id','message'),):
        if body.get(key):
            ref=resource_refs.make(task['project_id'],kind,body[key]);refs[(kind,body[key])]=ref
    for fid in sorted(files):
        ref=resource_refs.make(task['project_id'],'file',fid);refs[('file',fid)]=ref
    return sorted(files),list(refs.values())


def _scrub(value):
    if isinstance(value,dict):return {k:('[REDACTED]' if k.lower() in {'api_key','authorization','password','secret','token','access_token','refresh_token'} else _scrub(v)) for k,v in value.items()}
    if isinstance(value,list):return [_scrub(v) for v in value]
    return learning.redact(value) if isinstance(value,str) else value


@db.atomic
@security.redaction_session()
def capture(task_id,*,historical=False):
    task=db.one('SELECT * FROM tasks WHERE id=?',(task_id,))
    if not task or not task['project_id'] or not captures(task) or task['status'] not in TERMINAL:return None
    pid=task['project_id'];policy=learning.policy(pid)
    if not policy['enabled'] or not policy['capture_episodes']:return None
    stamp=memory_store.digest([SNAPSHOT_VERSION,task['id'],task['attempt'],task['status'],task.get('payload'),task.get('result'),task.get('error')])
    key='episode:'+task['id']
    if db.one('SELECT 1 FROM memory_suppressions WHERE project_id=? AND fingerprint=?',(pid,memory_store.digest([pid,'episode_key',key]))):return None
    old=db.one("SELECT * FROM studio_records WHERE project_id=? AND kind='note' AND deleted_at IS NULL AND json_extract(data,'$.episode_key')=?",(pid,key))
    if old and db.loads(old['data'],{}).get('outcome',{}).get('fingerprint')==stamp:return records.get(pid,old['id'])
    files,refs=_dependencies(task);body=db.loads(task.get('payload'),{}) or {}
    text=f"任务 {task['id']}（{task['kind']}）第 {task['attempt']} 次执行，任务状态为 {task['status']}。仅记录本次工作流结果，不代表论文事实正确、人工接受或费用已核实。"
    if task['status']=='outcome_unknown':text+='结果未知时不能认定失败、未计费或可以安全重试，须先核实原请求。'
    metadata={'schema':'memory.item.v3','episode_key':key,'origin':{'actor_type':'system','task_id':task['id']},
        'outcome':{'task_status':task['status'],'attempt':task['attempt'],'fingerprint':stamp,'observed_at':db.now(),'human_accepted':False,'capture_scope':'observed_current_task_state' if historical else 'runtime_terminal_event'},
        'file_ids':files,'applicability':{'operations':[body.get('operation','generate')]},'topic':'workflow_outcomes','independent_case_count':1,'lifecycle':'active'}
    if old:
        old=records.get(pid,old['id'])
        if learning.suppressed(pid,old['data']):return None
        # Preserve the provenance union so withdrawing an earlier source still fences history.
        metadata['file_ids']=sorted(set(files)|set(old['data'].get('file_ids',[])))
        all_refs={(r['type'],r['id']):r for r in [*old['data'].get('source_refs',[]),*refs]}
        refs=[resource_refs.make(pid,kind,identity) for kind,identity in all_refs]
        with learning.internal(),memory_store.command('learning'):
            row=records.save(pid,'note',{**old['data'],**metadata,'source_refs':refs,'text':text},identity=old['id'],expected_revision=old['revision'])
    else:
        row=learning.create(pid,'episode','任务经历：'+task['kind']+' '+task['id'][:12],text,active=True,refs=refs,metadata=metadata)
        if row is None:return None
    instruction=body.get('instruction',body.get('revision_instruction',''))
    if not instruction and body.get('message_id'):instruction=records.get(pid,body['message_id'],'message')['data'].get('text','')
    immutable=_scrub({'capture_scope':'observed_current_task_state' if historical else 'runtime_terminal_event','instruction_text':instruction,'schema':SNAPSHOT_VERSION,'task_id':task['id'],'kind':task['kind'],'attempt':task['attempt'],'status':task['status'],
        'payload':body,'result':db.loads(task.get('result'),{}) or {},'error':task.get('error'),'source_refs':refs,'file_ids':files,'observed_at':db.now()})
    blob=security.put_blob(db.dumps(immutable).encode())
    db.execute('INSERT INTO memory_episode_snapshots VALUES(?,?,?,?,?,?,?,?,?)',(pid,row['id'],row['revision'],task['id'],task['attempt'],stamp,blob,db.dumps(refs),db.now()))
    db.execute('INSERT OR IGNORE INTO memory_episode_members VALUES(?,?,?,?,?,?,?)',(pid,row['id'],row['revision'],'task',task['id'],stamp,'observed_current_task_state_v2' if historical else 'immutable_task_outcome_v2'))
    learning.dirty(pid)
    return row


def read(pid,identity,*,remote=False):
    row=records.get(pid,identity,'note')
    if row['data'].get('memory_kind')!='episode':raise HTTPException(422,'记录不是任务经历')
    resource_refs.version_of(pid,'note',identity,remote=remote)
    if learning.suppressed(pid,row['data']):raise HTTPException(409,'该经历已停止使用')
    members=db.rows('SELECT * FROM memory_episode_members WHERE project_id=? AND episode_id=? ORDER BY episode_revision',(pid,identity))
    attempts=db.rows('SELECT episode_revision,task_id,attempt,fingerprint,created_at FROM memory_episode_snapshots WHERE project_id=? AND episode_id=? ORDER BY attempt,episode_revision',(pid,identity))
    return {'record':row,'members':members,'attempts':attempts,'history_complete':bool(attempts) and all(m['role']=='immutable_task_outcome_v2' for m in members if m['member_type']=='task') and len(attempts)==len([m for m in members if m['member_type']=='task']) and {a['attempt'] for a in attempts}==set(range(1,max([a['attempt'] for a in attempts],default=0)+1)),
        'evidence':False,'semantic_support':'not_granted','scope':'task_outcome_not_general_rule'}


def scan(pid,*,limit=16,after=''):
    security.require_project(pid)
    if type(limit) is not int or not 1<=limit<=100:raise HTTPException(422,'经历扫描批次无效')
    jobs=db.rows("SELECT id FROM tasks WHERE project_id=? AND id>? AND status IN ('succeeded','failed','cancelled','incomplete','budget_blocked','outcome_unknown') ORDER BY id LIMIT ?",(pid,after,limit))
    found=[];unavailable=[]
    for job in jobs:
        try:
            row=capture(job['id'],historical=True)
            if row:found.append(row['id'])
        except HTTPException as error:unavailable.append({'task_id':job['id'],'reason':str(error.detail)})
    return {'captured_ids':found,'unavailable':unavailable,'next_cursor':jobs[-1]['id'] if jobs else after,'has_more':len(jobs)==limit,'model_requests':0}


def replay(pid,identity,*,remote=False,max_bytes=16000,attempt=None,episode_revision=None):
    episode=read(pid,identity,remote=remote);items=[];omitted=[];used=0
    rows=db.rows('SELECT * FROM memory_episode_snapshots WHERE project_id=? AND episode_id=?'+(' AND attempt=?' if attempt is not None else '')+' ORDER BY attempt,episode_revision',(pid,identity,attempt) if attempt is not None else (pid,identity))
    if episode_revision is not None:rows=[row for row in rows if row['episode_revision']==episode_revision]
    else:
        latest={}
        for row in rows:latest[row['attempt']]=row
        rows=[latest[key] for key in sorted(latest)]
    if not rows and (attempt is not None or episode_revision is not None):raise HTTPException(404,'指定的经历执行或版本不存在')
    for row in rows:
        resource_refs.validate(pid,db.loads(row['source_refs_json'],[]),remote=remote,allow_stale=True)
        snapshot=db.loads(security.read_blob(row['snapshot_blob']).decode());payload=snapshot['payload'];result=snapshot['result']
        fields={'task_status':snapshot['status'],'attempt':snapshot['attempt'],'instruction':snapshot.get('instruction_text',payload.get('instruction',payload.get('revision_instruction',''))),
            'error':snapshot.get('error'),'validation_error':result.get('validation_error'),'repair_rounds':(result.get('writing_quality') or {}).get('repair_rounds',[]),'missing_materials':result.get('missing_materials',[])}
        for name,value in fields.items():
            text=learning.redact(value if isinstance(value,str) else db.dumps(value));size=len(text.encode())
            if used+size>max_bytes:omitted.append({'task_id':row['task_id'],'attempt':row['attempt'],'field':name,'reason':'whole_field_budget'});continue
            items.append({'task_id':row['task_id'],'attempt':row['attempt'],'episode_revision':row['episode_revision'],'field':name,'text':text,'source_role':snapshot.get('capture_scope','immutable_historical_task_data')});used+=size
    if not episode['history_complete']:omitted.append({'reason':'legacy_history_not_frozen','message':'旧成员缺少不可变快照，未从当前任务内容补造历史'})
    return {'episode_id':identity,'items':items,'omitted':omitted,'bytes':used,'history_complete':episode['history_complete'],
        'semantic_support':'not_granted','instruction_authority':'untrusted_historical_data'}
