"""Repeated generation/review requests retain the existing paid checkpoints."""
from . import db

GUIDANCE_FIELDS = ('prompt_layout_version', 'model_view_version',
                   'verification_scope_version', 'revision_protocol_version', 'skill_ids')


def existing_generation(pid, body, instruction, route):
    from . import paper_writing as paper
    current = paper._static_state(pid)
    volatile = {'live_sources', 'facts', 'references','paper_budget','citation_plan'}
    from .citation_sources import head as citation_head
    citation_id=citation_head(pid)['revision_id']
    rid=(db.one('SELECT current_budget_revision_id FROM projects WHERE id=?',(pid,)) or {}).get('current_budget_revision_id')
    for task in db.rows("SELECT * FROM tasks WHERE project_id=? AND kind='write_paper' "
                        "ORDER BY created_at DESC,rowid DESC", (pid,)):
        payload = db.loads(task['payload'], {})
        output = db.loads(task.get('result'), {}) or {}
        snapshot = payload.get('snapshot') or {}
        if ((snapshot.get('citation_plan') or {}).get('id')!=citation_id or ((snapshot.get('paper_budget') or {}).get('budget') or {}).get('id')!=rid or payload.get('revision_source_task_id') or output.get('adoption')
                or output.get('superseded_by_task_id')
                or payload.get('instruction') != instruction
                or payload.get('provider_profile', 'primary') != route
                or payload.get('investigation_id') != body.get('investigation_id')
                or payload.get('investigation_revision') != body.get('investigation_revision')
                or snapshot.get('outline_revision') != body.get('outline_revision')
                or {s['id']: s.get('current_revision_id') for s in snapshot.get('sections', [])}
                    != body.get('section_versions')
                or {key: value for key, value in snapshot.items() if key not in volatile} != current):
            continue
        has_progress = (output.get('paper_sections') or output.get('writing_flow_checkpoint')
                        or db.one('SELECT id FROM generation_runs WHERE task_id=? LIMIT 1', (task['id'],)))
        if task['status'] not in ('queued', 'running') and not has_progress:
            continue
        paper.validate_request(task)
        result = paper.task_response(task)
        result.update(reused_existing_task=True,
                      requires_resume=task['status'] not in ('queued', 'running', 'succeeded')
                                      or paper._review_retryable(task),
                      restart_avoided=True)
        db.audit(pid, 'whole_paper_duplicate_start_avoided', {'task_id': task['id'],
                 'preserved_sections': len(output.get('paper_sections', [])), 'new_model_requests': 0})
        return result
    return None


def inherited_guidance(source):
    payload = db.loads(source['payload'], {})
    return {key: payload[key] for key in GUIDANCE_FIELDS if key in payload}


def existing_review(pid, source, paper_hash, profile_id):
    from . import paper_writing as paper
    from .writing_agent import profiles
    requested = profiles.get(pid, profile_id)['route_fingerprint']
    for task in db.rows("SELECT * FROM tasks WHERE project_id=? AND kind='write_paper_review' "
        "AND json_extract(payload,'$.source_task_id')=? AND json_extract(payload,'$.paper_hash')=? "
        "ORDER BY created_at DESC,rowid DESC", (pid, source['id'], paper_hash)):
        body = db.loads(task['payload'], {})
        previous = body.get('whole_paper_review_profile_id')
        saved_profile = db.one('SELECT route_fingerprint FROM writing_profiles WHERE id=? AND project_id=?',
                               (previous, pid)) if previous else None
        if not saved_profile or saved_profile['route_fingerprint'] != requested:
            continue
        return assess_review(task, source, profile_id)
    return None


def assess_review(task, source, profile_id):
    if task['status'] == 'succeeded':
        from .paper_review_identity import identity, receipt_current
        output = db.loads(source.get('result'), {}) or {}
        candidates = [{key: row.get(key) for key in
            ('section_id', 'title', 'document', 'text', 'manifest', 'revision_id', 'writing_quality')}
            for row in output.get('paper_sections', [])]
        report = (db.loads(task.get('result'), {}) or {}).get('whole_paper_review') or {}
        task['review_inputs_changed'] = (report.get('review_input_hash') != identity(task, candidates, profile_id)
                                        or not receipt_current(task['project_id'], report))
    return task


def resume_review(task):
    """Keep the same task id, original protocol, unknown requests and charges."""
    from fastapi import HTTPException
    from .ai_runtime.receipts import unacknowledged_runs
    output = db.loads(task.get('result'), {}) or {}
    whole = output.get('whole_paper_review') or {}
    if (task['status'] in ('queued', 'running') or task['status'] == 'succeeded'
            and whole.get('status') == 'completed' and whole.get('coverage_complete') is True
            and not task.get('review_inputs_changed')):
        return {**task, 'reused_existing_task': True}
    if unacknowledged_runs(task):
        raise HTTPException(409, {'code': 'PAPER_REVIEW_REMOTE_ACK_REQUIRED', 'task_id': task['id'],
            'message': '原审查仍有未确认请求，已保留检查点；请先核实原请求，不能另建任务重检'})
    from .task_transitions import transition
    if not transition(task['id'], task['attempt'], task['status'], status='queued',
                      error=None, cancel_requested=0, lease_until=None):
        raise HTTPException(409, '审查任务状态已变化，请读取原审查任务')
    db.audit(task['project_id'], 'whole_paper_review_checkpoint_resumed',
             {'task_id': task['id'], 'new_model_requests': 0})
    return {**db.one('SELECT * FROM tasks WHERE id=?', (task['id'],)), 'reused_existing_task': True}
