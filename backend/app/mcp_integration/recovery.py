"""Classify interrupted attempts before any enclosing task can be re-queued."""
from .. import db
from . import billing


def recover(task):
    calls = db.rows('SELECT * FROM mcp_calls WHERE project_id=? AND task_id=?', (task['project_id'], task['id']))
    if not calls: return None
    unknown = waiting = False
    for call in calls:
        attempt = db.one('SELECT * FROM mcp_call_attempts WHERE call_id=? ORDER BY attempt_no DESC LIMIT 1', (call['id'],))
        state = call['state']
        if state == 'awaiting_input' and db.one('SELECT id FROM mcp_legacy_inputs WHERE call_id=?', (call['id'],)):
            state = 'needs_review'
            db.execute("UPDATE mcp_legacy_inputs SET state='session_closed',updated_at=? WHERE call_id=? AND state='pending'", (db.now(), call['id']))
        if state in ('sending', 'reserved') and attempt and attempt['raw_blob']:
            state = 'response_received'
        elif state == 'sending' or state == 'reserved' and attempt and attempt['sent_at']:
            state = 'outcome_unknown'
            billing.finish(call['id'], sent=True, completed=False)
        db.execute('UPDATE mcp_calls SET state=?,updated_at=? WHERE id=?', (state, db.now(), call['id']))
        unknown |= state in ('outcome_unknown', 'needs_review')
        waiting |= state in ('awaiting_input', 'continued')
    if unknown: return 'outcome_unknown', 'MCP发送后中断，执行结果未知；不会自动重发，请在调用历史中核对'
    if waiting: return 'incomplete', 'MCP等待用户补充输入；请在调用历史中处理'
    if task['kind'] == 'mcp_call': return 'queued', '从MCP持久化检查点恢复；已收到的响应不会重发'
    return None
