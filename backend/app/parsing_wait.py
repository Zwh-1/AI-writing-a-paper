"""Durable parser polling yields its project slot to a waiting autopilot."""
import time
from . import db
from .ai_contracts import canonical, digest
from .task_scheduling import WorkUnitYield


class ParserWait(WorkUnitYield):
    def __init__(self, not_before, remote=False):
        super().__init__(not_before)
        # Keep the existing remote occupancy until its saved job is queried again.
        self.unknown=remote


def pending_files(pid):
    rows=db.rows("""SELECT t.id,t.status,t.phase,json_extract(t.payload,'$.file_id') AS file_id
        FROM tasks t WHERE t.project_id=? AND t.kind='parse' AND t.status IN ('queued','running')
        AND json_extract(t.payload,'$.advanced_parsing')=1""",(pid,))
    return {r['file_id']:r for r in rows if r['file_id']}


def yield_to_autopilot(task, record=None):
    # Direct calls and nested parser work cannot unwind the root queue runner.
    from .task_transitions import active_owner, assert_current
    if task.get('kind')!='parse':return
    owner=active_owner()
    if not owner or owner['id']!=task['id'] or owner['attempt']!=task.get('attempt'):return
    waiting=db.one("""SELECT id FROM tasks WHERE project_id=? AND kind='materials_rules_autopilot'
        AND status='queued' AND cancel_requested=0 LIMIT 1""",(task['project_id'],))
    if not waiting:return
    data=(record or {}).get('data',{})
    if record and (data.get('phase')!='processing' or not data.get('job_id')):return
    cursor={'schema':'parser.wait.v1','record_id':(record or {}).get('id'),'job_id':data.get('job_id'),
            'waiting_for':'remote_parser' if record else 'parser_capacity','resubmit':False}
    now=time.time();next_poll=now+30
    # Legacy tasks may predate ai_task_execution; retain their absent deadline.
    policy={'version':'task.deadline.v1','work_unit_seconds':30,'task_deadline_at':None,
            'transport_idle_seconds':900,'background_max_wait_seconds':120,'task_class':'background'}
    with db.transaction():
        if assert_current(task)['status']!='running':raise InterruptedError('解析任务不再由当前执行器持有')
        db.execute("""INSERT OR IGNORE INTO ai_task_execution(task_id,project_id,policy_blob,policy_hash,task_class,claimed_epoch,updated_at)
            VALUES(?,?,?,?,?,?,?)""",(task['id'],task['project_id'],canonical(policy),digest(policy),'background',task['attempt'],db.now()))
        db.execute('UPDATE ai_task_execution SET work_cursor_blob=?,claimed_epoch=?,updated_at=? WHERE task_id=?',
            (canonical(cursor),task['attempt'],db.now(),task['id']))
    from .tasks import event
    phase='原解析作业仍在运行，已保存查询位置；先处理已就绪资料' if record else '等待解析容量，先处理已就绪资料'
    event(task['id'],phase,10,{'parser_wait':cursor,'next_poll_at':next_poll})
    raise ParserWait(next_poll,remote=bool(record))


def native_checkpoint(task, file_id):
    """A poll retry must not recreate sources that other tasks are using."""
    original=db.one('SELECT * FROM files WHERE id=? AND project_id=?',(file_id,task['project_id']))
    if not original or original['status']!='ready':return None
    record=db.one("""SELECT id FROM studio_records WHERE project_id=? AND owner_id=? AND kind='parse_result'
        AND deleted_at IS NULL AND json_extract(data,'$.task_id')=? AND json_extract(data,'$.file_hash')=?
        AND json_extract(data,'$.job_id') IS NOT NULL LIMIT 1""",(task['project_id'],file_id,task['id'],original['sha256']))
    if not record:return None
    from .material_quality import summary
    return {'file_id':file_id,'pages':original['pages'],'quality':summary(original),'external_requests':False,'native_checkpoint_reused':True}
