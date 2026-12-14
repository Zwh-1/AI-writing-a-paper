"""Fenced node snapshots; actual remote execution facts stay in the old ledger."""
import hashlib
from fastapi import HTTPException
from .. import db, security, provider
from ..ai_request_cache import digest


def owner(task):
    live = db.one('SELECT project_id,status,attempt,cancel_requested FROM tasks WHERE id=?', (task['id'],))
    if (not live or live['project_id'] != task['project_id'] or live['status'] != 'running'
            or live['attempt'] != task.get('attempt') or live['cancel_requested']):
        raise InterruptedError('AI工作流执行代次失效或已取消')


def acknowledged_run_ids(task):
    """Read the owning task's stored consent, never a caller's transient payload."""
    live=db.one('SELECT payload FROM tasks WHERE id=? AND project_id=?',(task['id'],task['project_id']))
    return set(db.loads(live['payload'],{}).get('acknowledged_run_ids',[])) if live else set()


def unacknowledged_runs(task, *, executing=()):
    """Share the persisted author-acknowledgement rule across workflow gates."""
    acknowledged=acknowledged_run_ids(task)
    rows = db.rows("SELECT id,status FROM generation_runs WHERE task_id=? AND status IN ('pending','sent','outcome_unknown')", (task['id'],))
    # The resume API records explicit author acknowledgement in the owning task.
    # It permits retrying that unknown request, without settling it or admitting
    # a pending/sent request outside the current parallel execution scope.
    return [row for row in rows if row['id'] not in executing and not (row['status']=='outcome_unknown' and row['id'] in acknowledged)]


def unresolved(task):
    from .parallel import active_run_ids
    if unacknowledged_runs(task,executing=active_run_ids(task)):
        raise provider.ProviderError('工作流仍有未核实模型请求，未自动重发或重计划', unknown=True)


def load(task, run_id, action_id, input_hash, validate):
    owner(task)
    unresolved(task)
    row = db.one('SELECT * FROM ai_node_receipts WHERE run_id=? AND action_id=? AND project_id=? AND task_id=?',
                 (run_id, action_id, task['project_id'], task['id']))
    if not row:
        return None
    if row['input_hash'] != input_hash:
        raise HTTPException(409, {'code': 'AI_NODE_INPUT_CHANGED', 'message': '工作流节点输入已变化，保留原结果；请建立明确的新任务。'})
    raw = security.safe_object(row['result_blob']).read_bytes()
    if hashlib.sha256(raw).hexdigest() != row['result_hash']:
        raise HTTPException(409, '工作流结果完整性校验失败')
    output = db.loads(raw.decode('utf-8'))
    validate(output)
    return output


def _input_clock(pid):
    row=db.one('SELECT revision FROM project_change_clock WHERE project_id=?',(pid,))
    return row['revision'] if row else None


def commit(task, run_id, action_id, input_hash, output, validate):
    # Full original/permission/repository validation is read work. It must not
    # hold the one global SQLite writer while sibling units save checkpoints.
    # Compare the input revision under the final writer fence; if it changed,
    # leave the transaction and repeat validation instead of trusting a stale
    # result or validating a whole manuscript inside the write transaction.
    raw=db.dumps(output).encode('utf-8')
    sha=security.put_blob(raw)
    result_hash=hashlib.sha256(raw).hexdigest()
    for _ in range(3):
        stamp=_input_clock(task['project_id'])
        validate(output)
        with db.transaction():
            owner(task)
            unresolved(task)
            if _input_clock(task['project_id'])!=stamp:
                continue
            old=db.one('SELECT * FROM ai_node_receipts WHERE run_id=? AND action_id=?',(run_id,action_id))
            if old:
                if (old['project_id']!=task['project_id'] or old['task_id']!=task['id']
                        or old['input_hash']!=input_hash or old['result_hash']!=result_hash):
                    raise HTTPException(409,'工作流节点已由另一执行者提交不同结果')
                return
            db.execute('INSERT INTO ai_node_receipts VALUES(?,?,?,?,?,?,?,?,?)',
                       (run_id,action_id,task['project_id'],task['id'],task['attempt'],input_hash,
                        sha,result_hash,db.now()))
            return
    raise HTTPException(409,{'code':'AI_NODE_INPUT_CHANGED',
        'message':'校验期间项目输入持续变化，已保留接收结果；请在输入稳定后继续。'})
