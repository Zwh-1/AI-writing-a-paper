"""Frozen deadlines, activity markers and fair scheduling at durable boundaries."""
import time
from contextlib import contextmanager
from contextvars import ContextVar
from . import db
from .ai_contracts import digest,canonical

_UNIT=ContextVar('work_unit',default=None)
_BURST=0
INTERACTIVE=frozenset({'project_brief','assistant','assistant_chat','write','agent_step','provider_probe','provider_image_probe','mcp_call','visual'})


def class_for(kind,payload=None):
    body=db.loads(payload,{}) if isinstance(payload,str) else payload or {}
    return 'interactive' if kind in INTERACTIVE or kind=='studio' and body.get('action')=='chat' else 'background'


class WorkUnitYield(Exception):
    def __init__(self,not_before=None):self.not_before=not_before


def initialize(task):
    from .optimization import for_task
    from .paper_delivery_policy import policy as delivery_policy
    delivery=delivery_policy(task)
    settings=db.setting('task_execution_policy',{})
    if not task['project_id'] or not for_task(task) and not delivery and not (settings.get('queue_timeout_seconds') or settings.get('first_content_seconds')):return
    policy={'version':'task.deadline.v1','work_unit_seconds':30,'task_deadline_at':None,
            'transport_idle_seconds':900,'background_max_wait_seconds':120,'task_class':class_for(task['kind'],task.get('payload'))}
    for key in ('work_unit_seconds','transport_idle_seconds','background_max_wait_seconds','queue_timeout_seconds','first_content_seconds'):
        if key in settings:policy[key]=settings[key]
    if settings.get('total_timeout_seconds') is not None:policy['task_deadline_at']=time.time()+settings['total_timeout_seconds']
    if delivery:policy['task_deadline_at']=min(policy['task_deadline_at'] or float('inf'),delivery['deadline_at'])
    db.execute('INSERT OR IGNORE INTO ai_task_execution(task_id,project_id,policy_blob,policy_hash,task_class,task_deadline_at,updated_at) VALUES(?,?,?,?,?,?,?)',
        (task['id'],task['project_id'],canonical(policy),digest(policy),policy['task_class'],policy['task_deadline_at'],db.now()))


def check_deadline(task,not_before=None):
    from .paper_delivery_policy import check
    check(task, max(time.time(),not_before or 0))
    row=db.one('SELECT task_deadline_at FROM ai_task_execution WHERE task_id=?',(task['id'],))
    if row and row['task_deadline_at'] is not None and max(time.time(),not_before or 0)>=row['task_deadline_at']:
        error=TimeoutError('任务总时限已到；已保存检查点')
        error.failure_phase='policy_before_http'
        raise error


@contextmanager
def unit(task):
    row=db.one('SELECT * FROM ai_task_execution WHERE task_id=?',(task['id'],))
    token=_UNIT.set({'task':task,'started':time.monotonic(),'policy':db.loads(row['policy_blob'],{})} if row else None)
    try:check_deadline(task);yield
    finally:_UNIT.reset(token)


def boundary(task,cursor=None):
    """Call only AFTER the caller has committed its resumable checkpoint."""
    check_deadline(task)
    state=_UNIT.get()
    semantic(task)
    if not state:return
    if time.monotonic()-state['started']>=state['policy'].get('work_unit_seconds',30):
        update(task,work_cursor_blob=canonical(cursor or {}))
        raise WorkUnitYield()


def waiting_at_boundary(task):
    """A pipeline drains at durable boundaries only when another task is waiting."""
    state=_UNIT.get()
    if not state or time.monotonic()-state['started']<state['policy'].get('work_unit_seconds',30):return False
    return bool(db.one("SELECT id FROM tasks WHERE status='queued' AND id<>? LIMIT 1",(task['id'],)))


def update(task,**values):
    """Scheduling state is owned by the same live epoch as business checkpoints."""
    if set(values)-{'work_cursor_blob','next_eligible_at','last_semantic_progress_at'}:raise ValueError('Invalid scheduling fields')
    with db.transaction():
        if not db.one('SELECT task_id FROM ai_task_execution WHERE task_id=?',(task['id'],)):return False
        from .task_transitions import assert_current
        live=assert_current(task)
        if live['status']!='running':raise InterruptedError('任务已让出，旧执行者不能写入调度状态')
        db.execute('UPDATE ai_task_execution SET '+','.join(k+'=?' for k in values)+',updated_at=? WHERE task_id=? AND claimed_epoch=?',
            (*values.values(),db.now(),task['id'],task['attempt']))


def semantic(task):
    update(task,last_semantic_progress_at=time.time())


def fenced_yield(task,not_before=None):
    from .task_transitions import transition
    with db.transaction():
        if not transition(task['id'],task['attempt'],'running',status='queued',lease_until=None,error=None):return False
        db.execute('UPDATE ai_task_execution SET next_eligible_at=?,claimed_epoch=?,updated_at=? WHERE task_id=?',
            (not_before,task['attempt'],db.now(),task['id']))
    return True


def activity_marker(task):
    execution=db.one('SELECT * FROM ai_task_execution WHERE task_id=?',(task['id'],))
    transport=db.one('SELECT a.id AS attempt_id,d.last_transport_activity_at,a.created_at,d.prepared_blob,a.state FROM provider_attempt_details d JOIN provider_attempts a ON a.id=d.attempt_id WHERE d.task_id=? ORDER BY a.created_at DESC,a.ordinal DESC LIMIT 1',(task['id'],))
    return execution,transport


def stop_reason(execution,transport,now=None):
    now=time.time() if now is None else now
    if not execution:return None
    if execution['task_deadline_at'] and now>=execution['task_deadline_at']:return 'task_deadline'
    if execution['next_eligible_at'] and now<execution['next_eligible_at']:return None
    policy=db.loads(execution['policy_blob'],{})
    if policy.get('first_content_seconds') and first_content_expired(execution['task_id'],policy['first_content_seconds'],now):return 'first_content_timeout'
    if transport and transport['state'] in ('send_started','response_received'):
        from datetime import datetime
        from . import security
        prepared=db.loads(security.safe_object(transport['prepared_blob']).read_text(encoding='utf-8'),{})
        limit=prepared.get('stage_limits',{}).get('timeout_seconds',600)
        if now-datetime.fromisoformat(transport['created_at']).timestamp()>=limit:return 'attempt_deadline'
        if transport['last_transport_activity_at'] and now-transport['last_transport_activity_at']>=policy.get('transport_idle_seconds',900):return 'transport_idle'
    return None


def first_content_expired(tid,seconds,now):
    from datetime import datetime
    pending=db.rows("""SELECT e.created_at FROM writing_events e JOIN provider_attempts a ON a.id=e.attempt_id
        JOIN tasks t ON t.id=e.task_id AND t.attempt=e.epoch AND t.status='running' AND t.cancel_requested=0
        WHERE e.task_id=? AND e.kind='send_started' AND json_extract(e.payload,'$.stream')=1
        AND a.state IN ('send_started','response_received') AND NOT EXISTS (
          SELECT 1 FROM writing_events next WHERE next.attempt_id=e.attempt_id AND
          (next.kind IN ('first_content','usage','attempt_finished') OR (next.kind='headers' AND json_extract(next.payload,'$.stream')=0)))""",(tid,))
    return any(now-datetime.fromisoformat(row['created_at']).timestamp()>=seconds for row in pending)


def expire_queued(connection,now):
    from datetime import datetime
    for row in connection.execute("""SELECT t.id,t.updated_at,e.policy_blob FROM tasks t JOIN ai_task_execution e ON e.task_id=t.id
        WHERE t.status='queued' AND json_extract(e.policy_blob,'$.queue_timeout_seconds') IS NOT NULL""").fetchall():
        if now-datetime.fromisoformat(row['updated_at']).timestamp() >= db.loads(row['policy_blob'])['queue_timeout_seconds']:
            connection.execute("UPDATE tasks SET status='failed',execution_state='failed_known',acceptance_state='failed',error='排队超时，本次尚未发送',updated_at=? WHERE id=? AND status='queued'",(db.now(),row['id']))


def request_stop(task,reason):
    with db.transaction():
        live=db.one('SELECT attempt,status FROM tasks WHERE id=?',(task['id'],))
        if live and live['attempt']==task['attempt'] and live['status']=='running':
            key='task_stop:'+task['id']+':'+str(task['attempt'])
            value=db.setting(key,None)
            if value is None:value={'reason':reason,'at':time.time()};db.set_setting(key,value)
            return value


def ready(task_id=None,*,task_class,project_exclusive=True,now=None):
    """Cheap idle probe; the write-transaction claim always repeats admission."""
    if task_class not in ('interactive','background'):raise ValueError('Unknown worker lane')
    arguments=[time.time() if now is None else now,*sorted(INTERACTIVE),task_class]
    sql=("SELECT 1 FROM tasks t LEFT JOIN ai_task_execution e ON e.task_id=t.id "
         "WHERE t.status='queued' AND (e.next_eligible_at IS NULL OR e.next_eligible_at<=?) "
         "AND COALESCE(e.task_class,CASE WHEN t.kind IN ("+','.join('?' for _ in INTERACTIVE)+
         ") OR (t.kind='studio' AND CASE WHEN json_valid(t.payload) THEN json_extract(t.payload,'$.action') END='chat') THEN 'interactive' ELSE 'background' END)=? ")
    if task_id is not None:sql+='AND t.id=? ';arguments.append(task_id)
    if project_exclusive:
        sql+=("AND NOT EXISTS(SELECT 1 FROM tasks running WHERE running.status='running' "
              "AND (running.project_id IS NULL OR t.project_id IS NULL OR running.project_id=t.project_id)) ")
    return db.one(sql+'LIMIT 1',arguments) is not None


def choose(connection,task_id=None,now=None,*,task_class=None,project_exclusive=False):
    global _BURST
    now=time.time() if now is None else now
    expire_queued(connection,now)
    rows=connection.execute("SELECT t.*,e.task_class,e.policy_blob FROM tasks t LEFT JOIN ai_task_execution e ON e.task_id=t.id WHERE t.status='queued' AND (e.next_eligible_at IS NULL OR e.next_eligible_at<=?)"+
        (' AND t.id=?' if task_id else '')+' ORDER BY t.created_at,t.id',(now,task_id) if task_id else (now,)).fetchall()
    if project_exclusive:
        active=connection.execute("SELECT project_id FROM tasks WHERE status='running'").fetchall()
        occupied={row['project_id'] for row in active}
        if None in occupied:return None
        rows=[row for row in rows if row['project_id'] not in occupied
              and (row['project_id'] is not None or not active)]
    if task_class is not None:
        if task_class not in ('interactive','background'):raise ValueError('Unknown worker lane')
        rows=[row for row in rows if (row['task_class'] or
              class_for(row['kind'],row['payload']))==task_class]
    if not rows:return None
    if task_class is not None:return rows[0]
    interactive=[r for r in rows if r['task_class']=='interactive'];background=[r for r in rows if r['task_class']!='interactive']
    old=False
    if background:
        from datetime import datetime
        threshold=db.loads(background[0]['policy_blob'],{}).get('background_max_wait_seconds',120)
        old=now-datetime.fromisoformat(background[0]['created_at']).timestamp()>=threshold
    # Aging may shorten a burst, but never schedule consecutive background
    # units while an interactive task is waiting.
    use_background=background and (not interactive or _BURST>=3 or old and _BURST>=1)
    selected=background[0] if use_background else interactive[0]
    _BURST=0 if use_background else _BURST+1
    return selected
