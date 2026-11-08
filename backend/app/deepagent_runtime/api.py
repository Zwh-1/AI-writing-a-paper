from fastapi import APIRouter,HTTPException
from pydantic import BaseModel,ConfigDict,Field
from .. import db,security,tasks,resource_refs
from . import policy,health,journal
from .contracts import digest

router=APIRouter()
class ResearchInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    question:str=Field(min_length=1,max_length=30000)
    mode:str='paper_research'
    source_refs:list[dict]=Field(default_factory=list,max_length=100)
    section_versions:dict[str,str]=Field(default_factory=dict,max_length=100)

def owned(pid,run_id):
    security.require_project(pid)
    row=db.one('SELECT * FROM deepagent_runs WHERE id=? AND project_id=?',(run_id,pid))
    if not row:raise HTTPException(404,'研究任务不存在')
    return row

def authorized(pid,row):
    manifest=journal.read(row['source_manifest_blob']);resource_refs.validate(pid,manifest.get('resource_refs',[]),remote=True)
    tasks._validate_model_source_inputs(pid,manifest)
    for op in db.rows('SELECT source_refs_json,mcp_call_id FROM deepagent_operations WHERE run_id=?',(row['id'],)):
        resource_refs.validate(pid,db.loads(op['source_refs_json'],[]),remote=True)
        if op['mcp_call_id']:
            from ..mcp_integration.executor import authorized_result
            authorized_result(pid,op['mcp_call_id'])

@router.get('/projects/{pid}/research-policy')
def get_policy(pid):
    security.require_project(pid);return {'policy':policy.settings(pid),'health':health.status(pid)}

@router.put('/projects/{pid}/research-policy')
def put_policy(pid,body:dict):
    security.require_project(pid);return policy.save(pid,body)

@router.post('/projects/{pid}/research-runs')
def create(pid,body:ResearchInput):
    security.require_project(pid)
    if body.mode not in ('paper_research','cross_chapter_review'):raise HTTPException(422,'独立研究模式无效')
    resource_refs.validate(pid,body.source_refs,remote=True)
    for sid,rid in body.section_versions.items():
        section=security.require_section(sid)
        if section['project_id']!=pid or section['current_revision_id']!=rid:raise HTTPException(409,'核查章节版本已变化')
    if not body.source_refs and not body.section_versions:raise HTTPException(422,'请明确选择研究材料或章节范围')
    return tasks.enqueue(pid,'deep_research',{**body.model_dump(),'research_depth':'deep'})

@router.get('/projects/{pid}/research-runs')
def list_runs(pid,task_id:str|None=None):
    security.require_project(pid)
    rows=db.rows('SELECT id,task_id,mode,status,section_id,conversation_id,pause_reason,created_at,updated_at FROM deepagent_runs WHERE project_id=?'+(' AND task_id=?' if task_id else '')+' ORDER BY created_at DESC LIMIT 100',[pid,*([task_id] if task_id else [])])
    return rows

@router.get('/projects/{pid}/research-runs/{run_id}')
def get_run(pid,run_id):
    row=owned(pid,run_id);authorized(pid,row)
    from ..budget_usage import charge
    refs=[];citations=[]
    for op in db.rows("SELECT result_blob FROM deepagent_operations WHERE run_id=? AND kind='business_tool' AND state='completed'",(run_id,)):
        value=journal.read(op['result_blob']) or {};data=value.get('data') or {}
        from .reading import citations as read_citations
        citations.extend(read_citations([op]))
        refs.extend(value.get('source_refs',[]));refs.extend(data.get('source_refs',[]) if isinstance(data,dict) else [])
        identities=[*value.get('observed_evidence_ids',[])]
        if isinstance(data,dict) and data.get('evidence_id'):identities.append(data['evidence_id'])
        for identity in identities:
            refs.append(resource_refs.make(pid,'evidence',identity))
    result=journal.read(row['result_blob'])
    for finding in (result or {}).get('findings',[]):
        for identity in finding['evidence_ids']:
            if db.one('SELECT id FROM evidence_items WHERE id=? AND project_id=?',(identity,pid)):
                refs.append(resource_refs.make(pid,'evidence',identity))
    refs=list({digest(ref):ref for ref in refs}.values())
    executions=db.rows('SELECT id,execution_path,role,status FROM deepagent_executions WHERE run_id=? ORDER BY rowid',(run_id,))
    for execution in executions:
        last=db.one("SELECT result_blob FROM deepagent_operations WHERE execution_id=? AND kind='model' AND state='completed' ORDER BY rowid DESC LIMIT 1",(execution['id'],))
        text=(journal.read(last['result_blob']) or {}).get('text','') if last else ''
        execution['report']=text[:16000] if isinstance(text,str) and execution['execution_path']!='root' else ''
        execution['counts']={r['kind']:r['n'] for r in db.rows("SELECT kind,COUNT(*) n FROM deepagent_operations WHERE execution_id=? AND state NOT IN ('rejected','failed_before_send') GROUP BY kind",(execution['id'],))}
    from .collaboration import view as collaboration_view
    task=db.one('SELECT * FROM tasks WHERE id=?',(row['task_id'],))
    return {**{k:row[k] for k in ('id','task_id','mode','status','section_id','conversation_id','pause_reason','checkpoint_sequence','created_at','updated_at')},
        'collaboration':collaboration_view(task,row),
        'policy':journal.read(row['policy_blob']),'result':result,'counts':journal.counts(run_id),'source_refs':refs,'citations':list({c['id']:c for c in citations}.values()),
        'active_seconds':row['active_seconds'],'metrics':db.loads(row['metrics_json'],{}),
        'charged':charge(pid,manifest_scope={'research_run_id':run_id}),
        'executions':executions,'orchestration':'managed' if journal.read(row['policy_blob'])['version']!='research.policy.v1' else 'model',
        'artifacts':db.rows('SELECT id,path,revision,classification FROM deepagent_artifacts WHERE run_id=? ORDER BY path,revision',(run_id,)),
        'operations':db.rows('SELECT id,kind,purpose,state,generation_run_id,mcp_call_id,tool_observation_id FROM deepagent_operations WHERE run_id=? ORDER BY rowid',(run_id,))}

@router.get('/projects/{pid}/research-runs/{run_id}/artifacts/{artifact_id}')
def get_artifact(pid,run_id,artifact_id):
    row=owned(pid,run_id);authorized(pid,row)
    artifact=db.one('SELECT * FROM deepagent_artifacts WHERE id=? AND run_id=? AND project_id=?',(artifact_id,run_id,pid))
    if not artifact:raise HTTPException(404,'研究产物不存在')
    resource_refs.validate(pid,db.loads(artifact['source_refs_json'],[]),remote=True)
    return {**{k:artifact[k] for k in ('id','path','revision','classification')},**journal.read(artifact['content_blob'])}

@router.post('/projects/{pid}/research-runs/{run_id}/resume')
def resume(pid,run_id):
    row=owned(pid,run_id);authorized(pid,row)
    with db.transaction():
        task=db.one('SELECT * FROM tasks WHERE id=? AND project_id=?',(row['task_id'],pid))
        if task['status'] in ('queued','running') or row['status'] in ('completed','limited','stale','cancelled'):raise HTTPException(409,'研究当前不可续接')
        if row['engine_fingerprint']!=health.fingerprint():raise HTTPException(409,'执行器版本变化，不能重新解释旧检查点')
        from .recovery import reconcile
        reconcile(task,row,stopped=True)
        from . import timing
        timing.recover(task,row)
        if db.one("SELECT id FROM deepagent_operations WHERE run_id=? AND state IN ('sending','outcome_unknown')",(run_id,)):raise HTTPException(409,'原调用结果未知，须先沿请求账本核对，不能自动重发')
        for op in db.rows("SELECT * FROM deepagent_operations WHERE run_id=? AND state='awaiting_input'",(run_id,)):
            from ..mcp_integration.executor import resolved_continuation
            call=resolved_continuation(pid,op['mcp_call_id']) if op['mcp_call_id'] else None
            if not call or call['state']!='completed':raise HTTPException(409,'原MCP调用尚未完成，请先处理待输入事项')
            db.execute("UPDATE deepagent_operations SET state='prepared' WHERE id=?",(op['id'],))
        db.execute("UPDATE deepagent_runs SET status='queued',pause_reason=NULL,updated_at=? WHERE id=?",(db.now(),run_id))
        db.execute("UPDATE deepagent_executions SET status='queued',updated_at=? WHERE run_id=? AND status!='completed'",(db.now(),run_id))
        db.execute("UPDATE tasks SET status='queued',cancel_requested=0,error=NULL,lease_until=NULL,updated_at=? WHERE id=?",(db.now(),task['id']))
        if row['writing_step_id']:
            db.execute("UPDATE writing_steps SET state='queued',error_json=NULL WHERE id=?",(row['writing_step_id'],))
            db.execute("UPDATE writing_sessions SET status='queued',updated_at=? WHERE id=?",(db.now(),row['writing_session_id']))
        db.audit(pid,'research_resumed',{'research_run_id':run_id,'task_id':task['id']})
    return {'task_id':task['id'],'run_id':run_id,'status':'queued'}

@router.post('/projects/{pid}/research-runs/{run_id}/cancel')
def cancel(pid,run_id):
    row=owned(pid,run_id)
    from ..main import cancel as cancel_task
    result=cancel_task(row['task_id'])
    if result['status']=='cancelled':journal.stop(db.one('SELECT * FROM tasks WHERE id=?',(row['task_id'],)),row,'cancelled','用户已取消研究')
    return result
