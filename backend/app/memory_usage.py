"""Memory delivery, application and outcomes are distinct append-only events."""
from fastapi import HTTPException
from . import db,security,research_records as records,resource_refs
from .memory_store import digest
from .memory_learning import redact

EVENTS={'retrieved','selected','read','delivered','applied','outcome_observed','evaluated'}


def record(task,item,event,*,stage='',detail=None):
    if event not in EVENTS:raise HTTPException(422,'记忆使用事件无效')
    if not task.get('project_id'):return
    pid=task['project_id'];owner=db.one('SELECT * FROM tasks WHERE id=? AND project_id=?',(task['id'],pid))
    if not owner:raise HTTPException(404,'记忆使用任务不存在')
    row=records.get(pid,item['id'],'note')
    if item['revision']!=row['revision']:raise HTTPException(409,'记忆版本已变化')
    resource_refs.version_of(pid,'note',row['id'],remote=event in ('read','delivered'))
    payload=detail or {};key=digest(payload)
    db.execute('INSERT OR IGNORE INTO memory_usage_events(project_id,task_id,stage,attempt,record_id,record_revision,event_kind,detail_json,input_hash,created_at) '
        'VALUES(?,?,?,?,?,?,?,?,?,?)',(pid,task['id'],stage or task['kind'],owner['attempt'],row['id'],row['revision'],event,db.dumps(payload),key,db.now()))


def list_usage(pid,identity,limit=100):
    row=records.get(pid,identity,'note');resource_refs.version_of(pid,'note',identity)
    rows=db.rows('SELECT * FROM memory_usage_events WHERE project_id=? AND record_id=? ORDER BY id DESC LIMIT ?',
                (pid,identity,min(100,max(1,limit))))
    return {'record_id':identity,'events':[{**row,'detail':db.loads(row.pop('detail_json'),{})} for row in rows],
            'delivery_proves_adherence':False}


def evaluate(pid,identity,body):
    if set(body)-{'task_id','expected_revision','event','note','confirm'}:raise HTTPException(422,'评价字段无效')
    if body.get('event') not in ('applied','evaluated') or body.get('confirm') is not True:
        raise HTTPException(422,'请明确确认观察或评价；发送成功不等于已遵循')
    note=body.get('note')
    if not isinstance(note,str) or not note.strip() or len(note)>2000:raise HTTPException(422,'请填写可核对的评价说明')
    row=records.get(pid,identity,'note')
    if row['revision']!=body.get('expected_revision'):raise HTTPException(409,'记忆版本已变化')
    task=db.one('SELECT * FROM tasks WHERE id=? AND project_id=?',(body.get('task_id'),pid))
    if not task:raise HTTPException(404,'任务不属于当前项目')
    if not db.one("SELECT id FROM memory_usage_events WHERE project_id=? AND task_id=? AND record_id=? AND record_revision=? AND event_kind='delivered'",(pid,task['id'],identity,row['revision'])):
        raise HTTPException(409,'该版本没有本任务的实际交付记录')
    record(task,{'id':identity,'revision':row['revision']},body['event'],detail={'method':'explicit_author_observation','note':redact(note),'actor':'local_author'})
    return list_usage(pid,identity)


def outcome(task):
    live=db.one('SELECT * FROM tasks WHERE id=? AND project_id=?',(task['id'],task['project_id']))
    if not live:return
    for row in db.rows("SELECT DISTINCT record_id,record_revision,stage FROM memory_usage_events WHERE task_id=? AND attempt=? AND event_kind='delivered'",(task['id'],live['attempt'])):
        # Preserve historical versions even if the author edited memory while
        # the request was in flight. This is an observation, never a promotion.
        detail={'task_status':live['status'],'method':'task_state_only','human_approval':False}
        db.execute('INSERT OR IGNORE INTO memory_usage_events(project_id,task_id,stage,attempt,record_id,record_revision,event_kind,detail_json,input_hash,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
            (task['project_id'],task['id'],row['stage'],live['attempt'],row['record_id'],row['record_revision'],'outcome_observed',db.dumps(detail),digest(detail),db.now()))


def observe(task,item,payload,*,scope='whole_memory',call_id=''):
    blob=security.put_blob(db.dumps(payload).encode())
    from .memory_store import command_hash
    stamp=command_hash(payload)
    record(task,item,'read',detail={'scope':scope,'call_id':call_id,'payload_blob':blob,'payload_hash':stamp})
    return {'id':item['id'],'revision':item['revision'],'scope':scope,'payload_hash':stamp}
