"""Read-only checks for an existing stopped manuscript; never queue model work."""
import ast
import json
from fastapi import HTTPException
from . import db, read_validation
from .database_errors import is_busy, busy_detail

STOPPED = ('failed', 'cancelled', 'budget_blocked', 'incomplete', 'outcome_unknown')


def stop_reason(error):
    raw = str(error or '')
    parsed = error if isinstance(error, dict) else None
    if parsed is None and len(raw) <= 20000:
        for decode in (json.loads, ast.literal_eval):
            try:
                value = decode(raw)
                if isinstance(value, dict):
                    parsed = value
                    break
            except (ValueError, SyntaxError, TypeError, RecursionError):
                pass
    result = {'code': str(parsed.get('code', '')) if parsed else '',
              'message': str(parsed.get('message') or raw) if parsed else raw,
              'raw': raw}
    lowered = result['message'].lower()
    if result['code'] in ('DATABASE_BUSY', 'SQLITE_BUSY', 'SQLITE_LOCKED') or any(
            text in lowered for text in ('database is locked', 'database table is locked',
                                        'database schema is locked', 'database is busy')):
        result.update(busy_detail())
    elif parsed and parsed.get('suggestion'):
        result['suggestion'] = str(parsed['suggestion'])
    return result


@read_validation.scope()
def validate_sources(task):
    from .writing_agent.provenance import revision_permissions
    payload = db.loads(task.get('payload'), {})
    if payload.get('independent_regeneration'):
        return []
    checked = []
    for section in payload.get('snapshot', {}).get('sections', []):
        rid = section.get('current_revision_id')
        if rid:
            revision_permissions(task['project_id'], rid)
            checked.append({'section_id': section['id'], 'revision_id': rid, 'status': 'ready'})
    return checked


@db.read_session()
def status(pid, tid):
    from . import paper_writing as paper
    task = paper.require_task(pid, tid)
    blockers = []
    checked = []
    rejected = []
    unavailable = False
    normalized_task = task
    if task['status'] not in STOPPED and not paper._review_retryable(task):
        blockers.append({'code': 'PAPER_NOT_STOPPED', 'message': '此整篇任务当前不能继续'})
    else:
        try:
            # Use the same immutable-input/candidate gates as the resume action.
            # No response restoration, state normalization or provider request.
            output = db.loads(task.get('result'), {}) or {}
            output, rejected, _ = paper.normalize_checkpoint_candidates(task, output)
            normalized_task = {**task, 'result': db.dumps(output)}
            from .runtime_identity import require_task_admission
            require_task_admission()
            paper.validate_request(normalized_task, checkpoint_output=output)
            checked = validate_sources(task)
        except HTTPException as error:
            detail = error.detail
            blockers.append(detail if isinstance(detail, dict) else {'message': str(detail)})
        except Exception as error:
            if not is_busy(error):
                raise
            unavailable = True
            blockers.append(busy_detail())
    return {'check_status': 'unavailable' if unavailable else 'blocked' if blockers else 'ready',
            'task_id': tid, 'status': task['status'], 'can_resume': not blockers,
            'checked_at': db.now(), 'blockers': blockers, 'sources': checked,
            'stop_reason': stop_reason(task.get('error')),
            'resume_requires_ack': bool(paper.uncheckpointed_runs(normalized_task)),
            'candidates_to_regenerate': len(rejected),
            'scope': 'frozen_inputs_sources_and_saved_candidates',
            'model_requests_sent': 0, 'task_queued': False}
