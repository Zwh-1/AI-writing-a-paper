"""Reconcile the small crash window between business ledger and callback journal."""
from .. import db
from . import journal

def reconcile(task,run,*,stopped=False):
    with db.transaction():
        if stopped:
            from fastapi import HTTPException
            current=db.one('SELECT * FROM tasks WHERE id=? AND project_id=?',(task['id'],run['project_id']))
            live=db.one('SELECT lease_epoch,status FROM deepagent_runs WHERE id=?',(run['id'],))
            if not current or not live or current['attempt']!=task['attempt'] or live['lease_epoch']!=task['attempt'] or current['status'] in ('queued','running','cancelled') or live['status'] in ('completed','limited','cancelled','stale'):
                raise HTTPException(409,'研究对账身份或状态已变化')
        else:journal.fence(task,run)
        for op in db.rows("SELECT * FROM deepagent_operations WHERE run_id=? AND state IN ('sending','outcome_unknown')",(run['id'],)):
            if op['kind']=='model':
                generation=db.one("SELECT id,status FROM generation_runs WHERE task_id=? AND json_extract(manifest,'$.deepagent_operation_id')=? ORDER BY rowid DESC LIMIT 1",(task['id'],op['id']))
                # The provider creates its durable pending record before HTTP.
                # A complete generation is replayed through the original adapter,
                # which revalidates sources and loads the saved native envelope.
                if (not generation and op['state']=='sending') or generation and generation['status'] in ('completed','failed_before_send','rejected'):
                    db.execute("UPDATE deepagent_operations SET state='prepared',generation_run_id=?,updated_at=? WHERE id=?",(generation['id'] if generation else None,db.now(),op['id']))
                else:db.execute("UPDATE deepagent_operations SET state='outcome_unknown',generation_run_id=?,updated_at=? WHERE id=?",(generation['id'] if generation else None,db.now(),op['id']))
            elif op['kind']=='business_tool':
                if op['purpose'].startswith('mcp__') and not op['mcp_call_id']:
                    found=db.one("SELECT id FROM mcp_calls WHERE project_id=? AND json_extract(budget_scope_json,'$.research_operation_id')=?",(task['project_id'],op['id']))
                    if found:
                        op['mcp_call_id']=found['id'];db.execute('UPDATE deepagent_operations SET mcp_call_id=? WHERE id=?',(found['id'],op['id']))
                if op['mcp_call_id']:
                    from ..mcp_integration.executor import resolved_continuation
                    call=resolved_continuation(task['project_id'],op['mcp_call_id'])
                    state='prepared' if call and call['state']=='completed' else 'awaiting_input' if call and call['state']=='awaiting_input' else 'outcome_unknown'
                else:
                    # Native research tools have no external writes; their own
                    # call_id journal replays locally without repeated adoption.
                    state='prepared'
                db.execute('UPDATE deepagent_operations SET state=?,updated_at=? WHERE id=?',(state,db.now(),op['id']))

def recover_task(task):
    """Classify interrupted research before the general task recovery dispatch."""
    from ..task_transitions import transition
    runs=db.rows("SELECT * FROM deepagent_runs WHERE task_id=? AND status NOT IN ('completed','limited','cancelled','stale')",(task['id'],))
    if not runs:return False
    status='queued'
    for run in runs:
        from . import timing
        timing.recover(task,run)
        run['lease_epoch']=task['attempt']
        db.execute('UPDATE deepagent_runs SET lease_epoch=? WHERE id=?',(task['attempt'],run['id']))
        if run['status']!='outcome_unknown':reconcile(task,run)
        blocked=db.one("SELECT state FROM deepagent_operations WHERE run_id=? AND state IN ('sending','outcome_unknown','awaiting_input') ORDER BY CASE state WHEN 'outcome_unknown' THEN 0 ELSE 1 END LIMIT 1",(run['id'],))
        if blocked or run['status']=='outcome_unknown':
            state='outcome_unknown' if not blocked or blocked['state']!='awaiting_input' else 'awaiting_input'
            if status!='outcome_unknown':status='outcome_unknown' if state=='outcome_unknown' else 'incomplete'
            db.execute('UPDATE deepagent_runs SET status=?,pause_reason=?,updated_at=? WHERE id=?',(state,'执行中断，原调用须先核对',db.now(),run['id']))
        else:db.execute("UPDATE deepagent_runs SET status='queued',updated_at=? WHERE id=?",(db.now(),run['id']))
        restored=db.one('SELECT status FROM deepagent_runs WHERE id=?',(run['id'],))['status']
        db.execute("UPDATE deepagent_executions SET status=?,updated_at=? WHERE run_id=? AND status!='completed'",(restored,db.now(),run['id']))
        if run['writing_step_id']:
            step_state='outcome_unknown' if status=='outcome_unknown' else 'failed' if status=='incomplete' else 'queued'
            db.execute('UPDATE writing_steps SET state=? WHERE id=?',(step_state,run['writing_step_id']))
            db.execute('UPDATE writing_sessions SET status=? WHERE id=?',(step_state,run['writing_session_id']))
    transition(task['id'],task['attempt'],'running',status=status,lease_until=None)
    return True
