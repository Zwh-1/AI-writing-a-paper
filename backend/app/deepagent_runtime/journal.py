"""Durable admission, replay, run-wide unknown barrier and task epoch fencing."""
import re
from functools import lru_cache
from copy import deepcopy
from .. import db,security
from .contracts import digest,ResearchStop

def blob(value):return security.put_blob(db.dumps(value).encode('utf-8'))
@lru_cache(maxsize=256)
def _read(path,stamp):return db.loads(path.read_text(encoding='utf-8'))

def read(value):
    if not value:return None
    path=security.safe_object(value);stat=path.stat()
    # Immutable object parsing is reusable; authorization is checked by callers.
    return deepcopy(_read(path,(stat.st_mtime_ns,stat.st_ctime_ns,stat.st_size)))

def fence(task,run):
    from ..task_transitions import assert_current
    live=assert_current(task)
    current=db.one('SELECT * FROM deepagent_runs WHERE id=? AND project_id=?',(run['id'],task['project_id']))
    if live['status']!='running' or not current or current['task_id']!=task['id'] or current['lease_epoch']!=task['attempt']:raise InterruptedError('研究执行租约已失效')
    if current['status'] in ('cancelled','stale','outcome_unknown'):raise ResearchStop(current['status'],'研究已停止：'+current['status'])
    return current

def execution(run,path,role='coordinator'):
    if not isinstance(path,str) or not re.fullmatch(r'root(?:/task:[A-Za-z0-9_.:-]{1,256})?',path):raise ResearchStop('failed','执行路径无效')
    old=db.one('SELECT * FROM deepagent_executions WHERE run_id=? AND execution_path=?',(run['id'],path))
    if old:return old
    parent=None
    if path!='root':
        if path.count('/task:')!=1:raise ResearchStop('failed','专家不允许递归委派')
        parent=execution(run,'root')['id']
    identity=db.uid();now=db.now()
    db.execute('INSERT INTO deepagent_executions VALUES(?,?,?,?,?,?,?,?,?,?)',(identity,run['project_id'],run['id'],parent,path,role,path.rsplit('/task:',1)[-1] if parent else None,'running',now,now))
    return db.one('SELECT * FROM deepagent_executions WHERE id=?',(identity,))

def counts(run_id):
    values={r['kind']:r['n'] for r in db.rows("SELECT kind,COUNT(*) n FROM deepagent_operations WHERE run_id=? AND state NOT IN ('rejected','failed_before_send') GROUP BY kind",(run_id,))}
    return {'model_responses':values.get('model',0),'business_tools':values.get('business_tool',0),'harness_tools':values.get('harness_tool',0)}

def admit(task,run,packet,kind,policy):
    path=packet['execution_path'];index=packet['operation_index'];segment=packet['resume_segment'];payload=packet['payload']
    if type(index) is not int or index<0:raise ResearchStop('failed','操作序号无效')
    key=digest([run['id'],segment,path,kind,index]);stamp=digest([payload,run['input_hash'],run['engine_fingerprint']])
    with db.transaction():
        current=fence(task,run)
        if segment!=current['resume_segment']:raise ResearchStop('stale','检查点段不一致')
        previous=db.one('SELECT * FROM deepagent_operations WHERE run_id=? AND logical_key=?',(run['id'],key))
        if previous and previous['request_hash']!=stamp:raise ResearchStop('stale','同一研究操作的输入变化，已停止重放')
        if previous and previous['state'] in ('completed','recoverable_error'):return previous,read(previous['result_blob'])
        if path!='root':
            child=db.one('SELECT id FROM deepagent_executions WHERE run_id=? AND execution_path=?',(run['id'],path))
            active=child and any((read(row['result_blob']) or {}).get('delegation',{}).get('execution_id')==child['id']
                for row in db.rows("SELECT result_blob FROM deepagent_operations WHERE run_id=? AND purpose='task' AND state='running'",(run['id'],)))
            if not active:raise ResearchStop('failed','子智能体委派已结束，不能新增调用')
        blocked=db.one("SELECT id FROM deepagent_operations WHERE run_id=? AND state IN ('sending','outcome_unknown') LIMIT 1",(run['id'],))
        if blocked:raise ResearchStop('outcome_unknown','研究存在结果未知的操作，须先核对原调用')
        if previous and previous['state']=='awaiting_input':return previous,None
        if previous:return previous,None
        used=counts(run['id'])
        limits={'model':('model_responses','max_model_responses'),'business_tool':('business_tools','max_business_tool_calls'),'harness_tool':('harness_tools','max_harness_tool_calls')}
        count,limit=limits[kind]
        if used[count]>=policy[limit] or kind!='model' and used['business_tools']+used['harness_tools']>=policy['max_total_tool_calls']:raise ResearchStop('limited','研究调用次数已到上限')
        if kind=='harness_tool' and payload.get('name')=='task':
            delegations=db.one("SELECT COUNT(*) n FROM deepagent_operations WHERE run_id=? AND purpose='task'",(run['id'],))['n']
            if path!='root' or delegations>=policy['max_delegations']:raise ResearchStop('limited','专家委派次数已到上限')
            active=db.one("SELECT COUNT(*) n FROM deepagent_operations WHERE run_id=? AND purpose='task' AND state='running'",(run['id'],))['n']
            if active>=policy['max_concurrency']:raise ResearchStop('failed','专家并发数超过冻结上限')
        ex=execution(run,path,payload.get('role','coordinator'));identity=db.uid();now=db.now()
        db.execute('INSERT INTO deepagent_operations(id,project_id,run_id,execution_id,logical_key,resume_segment,operation_index,kind,purpose,request_hash,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (identity,run['project_id'],run['id'],ex['id'],key,segment,index,kind,payload.get('name') or payload.get('purpose','research'),stamp,'prepared',now,now))
        return db.one('SELECT * FROM deepagent_operations WHERE id=?',(identity,)),None

def delegate(task,run,operation,payload,available):
    args=payload.get('arguments') or {};role=args.get('subagent_type');call_id=payload.get('tool_call_id')
    if role not in {item['name'] for item in available}:raise ResearchStop('failed','专家角色不在冻结研究范围内')
    if not isinstance(call_id,str) or not call_id:raise ResearchStop('failed','委派缺少稳定调用ID')
    with db.transaction():
        fence(task,run)
        child=execution(run,'root/task:'+call_id,role)
        if child['role']!=role:raise ResearchStop('stale','同一委派的专家角色已变化')
        for old in db.rows("SELECT id,result_blob FROM deepagent_operations WHERE run_id=? AND purpose='task' AND id!=?",(run['id'],operation['id'])):
            if (read(old['result_blob']) or {}).get('delegation',{}).get('execution_id')==child['id']:
                raise ResearchStop('stale','委派调用ID已被其他操作使用')
        metadata={'operation_id':operation['id'],'delegation':{'execution_id':child['id'],'role':role,
            'description':str(args.get('description',''))[:4000]}}
        if payload.get('followup'):
            metadata['delegation'].update(followup_message_id=payload['followup']['message_id'],followup=payload['followup'])
        db.execute('UPDATE deepagent_operations SET result_blob=? WHERE id=?',(blob(metadata),operation['id']))
        db.execute("UPDATE deepagent_executions SET status='queued',updated_at=? WHERE id=? AND status!='completed'",(db.now(),child['id']))
        return metadata

def complete_tool(task,run,operation,path):
    with db.transaction():
        fence(task,run)
        owner=db.one('SELECT execution_path FROM deepagent_executions WHERE id=?',(operation['execution_id'],))
        if not owner or owner['execution_path']!=path:raise ResearchStop('failed','本地工具完成身份不匹配')
        metadata=read(operation['result_blob']) or {'operation_id':operation['id']}
        current=db.one('SELECT state FROM deepagent_operations WHERE id=? AND run_id=?',(operation['id'],run['id']))
        if current['state']=='completed':return
        if current['state']!='running':raise ResearchStop('failed','本地工具尚未执行或已经停止，不能完成')
        child=metadata.get('delegation',{}).get('execution_id')
        if child:
            if db.one("SELECT id FROM deepagent_operations WHERE execution_id=? AND state NOT IN ('completed','recoverable_error','rejected','failed_before_send') LIMIT 1",(child,)):
                raise ResearchStop('failed','专家还有未完成或结果未知的操作，不能完成委派')
            db.execute("UPDATE deepagent_executions SET status='completed',updated_at=? WHERE id=? AND run_id=?",(db.now(),child,run['id']))
        finish(task,run,operation,metadata)

def stop(task,run,status,message):
    """Cancellation must close child states even after assert_current rejects work."""
    with db.transaction():
        live=db.one('SELECT project_id,attempt,cancel_requested,status FROM tasks WHERE id=?',(task['id'],))
        current=db.one('SELECT task_id,project_id,lease_epoch,status FROM deepagent_runs WHERE id=?',(run['id'],))
        if not live or not current or live['project_id']!=task['project_id'] or current['project_id']!=task['project_id'] or current['task_id']!=task['id'] or live['attempt']!=task['attempt'] or current['lease_epoch']!=task['attempt']:return
        if current['status'] in ('completed','limited','stale','cancelled'):return
        if live['cancel_requested'] or live['status']=='cancelled':status='cancelled'
        db.execute('UPDATE deepagent_runs SET status=?,pause_reason=?,updated_at=? WHERE id=?',(status,message,db.now(),run['id']))
        db.execute("UPDATE deepagent_executions SET status=?,updated_at=? WHERE run_id=? AND status!='completed'",(status,db.now(),run['id']))

def finish(task,run,operation,result,*,state='completed',generation_run_id=None,mcp_call_id=None,tool_observation_id=None,refs=()):
    with db.transaction():
        fence(task,run)
        db.execute('UPDATE deepagent_operations SET state=?,result_blob=?,generation_run_id=?,mcp_call_id=?,tool_observation_id=?,source_refs_json=?,updated_at=? WHERE id=?',
            (state,blob(result),generation_run_id,mcp_call_id,tool_observation_id,db.dumps(list(refs)),db.now(),operation['id']))

def mark(task,run,operation,state):
    with db.transaction():
        fence(task,run);db.execute('UPDATE deepagent_operations SET state=?,updated_at=? WHERE id=?',(state,db.now(),operation['id']))
        if state=='sending':db.execute("UPDATE deepagent_executions SET status='running',updated_at=? WHERE id=?",(db.now(),operation['execution_id']))

def set_status(task,run,status,message=None):
    with db.transaction():
        fence(task,run);db.execute('UPDATE deepagent_runs SET status=?,pause_reason=?,updated_at=? WHERE id=?',(status,message,db.now(),run['id']))
