"""Local object links. Content continues through current authorization readers."""
import base64,json,sqlite3
from fastapi import HTTPException
from .. import db,security
from ..ai_contracts import canonical,digest


def link(task,kind,identity,stage='task',parent=None):
    try:
        db.execute('INSERT OR IGNORE INTO ai_trace_links VALUES(?,?,?,?,?,?,?,?,?)',
            (digest([task['id'],stage,kind,identity]),task['project_id'],task['id'],stage,parent,kind,str(identity),task.get('attempt',0),db.now()))
        return True
    except (sqlite3.Error,OSError,ValueError):return False


def view(pid,tid,cursor=None,limit=100):
    security.require_project(pid)
    task=db.one('SELECT * FROM tasks WHERE id=? AND project_id=?',(tid,pid))
    if not task:raise HTTPException(404,'任务不属于项目')
    if type(limit) is not int or not 1<=limit<=500:raise HTTPException(422,'追踪每页最多500条')
    complete=True
    archives=[{'id':a['id'],'restored':a.get('restored',False)} for a in db.setting('context_archives:'+pid,[]) if tid in a.get('task_ids',[])]
    for table,field,kind in (('request_intents','id','request_intent'),('generation_runs','id','generation_run'),
        ('ai_context_receipts','id','context_receipt'),('tool_observations','id','tool_observation')):
        query=('SELECT o.id FROM tool_observations o JOIN writing_steps s ON s.id=o.step_id WHERE s.task_id=?' if table=='tool_observations' else 'SELECT '+field+' AS id FROM '+table+' WHERE task_id=?')
        for row in db.rows(query,(tid,)):
            if not db.one('SELECT id FROM ai_trace_links WHERE project_id=? AND task_id=? AND object_kind=? AND object_id=?',(pid,tid,kind,row['id'])):
                complete=link(task,kind,row['id']) and complete
    for row in db.rows('SELECT a.id FROM provider_attempts a JOIN request_intents i ON i.id=a.intent_id WHERE i.task_id=?',(tid,)):
        complete=link(task,'provider_attempt',row['id']) and complete
    result=db.loads(task.get('result'),{})
    if result:
        complete=link(task,'candidate',digest(result)) and complete
    for item in db.rows('SELECT id FROM quality_experiment_items WHERE task_id=? AND project_id=?',(tid,pid)):
        complete=link(task,'quality_item',item['id']) and complete
        for assessment in db.rows('SELECT id FROM quality_assessments WHERE item_id=? AND project_id=?',(item['id'],pid)):
            complete=link(task,'quality_assessment',assessment['id']) and complete
    after='';args=[pid,tid]
    if cursor:
        try:
            value=json.loads(base64.urlsafe_b64decode(cursor).decode())
            if value['scope']!=digest([pid,tid]):raise ValueError()
            after=value['after']
        except (ValueError,KeyError,TypeError):raise HTTPException(422,'追踪游标无效')
    rows=db.rows('SELECT * FROM ai_trace_links WHERE project_id=? AND task_id=? AND id>? ORDER BY id LIMIT ?',(*args,after,limit+1))
    truncated=len(rows)>limit;rows=rows[:limit]
    next_cursor=base64.urlsafe_b64encode(canonical({'scope':digest([pid,tid]),'after':rows[-1]['id']}).encode()).decode() if truncated else None
    intents=db.one('SELECT COUNT(*) n FROM request_intents WHERE task_id=?',(tid,))['n']
    attempts=db.one('SELECT COUNT(*) n FROM provider_attempts a JOIN request_intents i ON i.id=a.intent_id WHERE i.task_id=?',(tid,))['n']
    sends=db.one("SELECT COUNT(*) n FROM request_execution_events e JOIN request_intents i ON i.id=e.intent_id WHERE i.task_id=? AND e.event_type='send_started'",(tid,))['n']
    from ..ai_runtime.policy import frozen
    return {'schema':'local.task.trace.v1','task_id':tid,'items':rows,'next_cursor':next_cursor,'truncated':truncated,
        'total':db.one('SELECT COUNT(*) n FROM ai_trace_links WHERE project_id=? AND task_id=?',(pid,tid))['n'],
        'complete':complete,'legacy':not bool(frozen(task).get('optimization')),'logical_requests':intents,'attempt_entries':attempts,'send_started':sends,
        'execution':db.one('SELECT * FROM ai_task_execution WHERE task_id=?',(tid,)),'archives':archives}


def receipt(pid,tid,identity):
    security.require_project(pid)
    from ..context_receipts import load
    row,value=load(pid,identity)
    if row['task_id']!=tid:raise HTTPException(404,'收据不属于当前任务')
    from .. import resource_refs
    def validate(value):
        if isinstance(value,dict):
            if {'type','id','version'}<=set(value):resource_refs.validate(pid,[value],remote=True)
            if isinstance(value.get('source_ref'),dict):resource_refs.validate(pid,[value['source_ref']],remote=True)
            for nested in value.values():validate(nested)
        elif isinstance(value,list):
            for nested in value:validate(nested)
    validate(value)
    return {'receipt':row,'value':value}
