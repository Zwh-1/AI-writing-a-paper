"""Read-only manuscript progress, transport evidence and conservative budget view."""
from datetime import datetime, timezone
import math
import time

from . import db


def _age(value, now):
    if value is None:
        return None
    try:
        stamp = float(value) if type(value) in (int, float) else datetime.fromisoformat(value).timestamp()
        return round(max(0., now - stamp), 1)
    except (TypeError, ValueError):
        return None


def coverage(output, plan=()):
    from .writing_agent.paper_pipeline import review_blocks
    from .paper_review_checks import hard_blockers
    sections = output.get('paper_sections') or []
    expected = {row['section_id']: {node['attrs']['nodeId'] for node, _, _ in review_blocks(row['document'])}
                for row in sections}
    review = output.get('whole_paper_review') or {}
    bound = bool(output.get('paper_hash') and review.get('paper_hash') == output['paper_hash'])
    read = {sid: set() for sid in expected}; checked = {sid: set() for sid in expected}
    for chunk in review.get('chunks', []) if bound else []:
        sid = chunk.get('section_id')
        if sid not in expected:
            continue
        ids = set(chunk.get('node_ids') or []) & expected[sid]
        read[sid].update(ids)
        receipt = chunk.get('coverage_receipt') or {}
        declared = receipt.get('declaration') == 'reported_true'
        follow = receipt.get('followup') or {}
        actual = {row['node_id'] for row in follow.get('receipts', []) if row.get('read') is True}
        if chunk.get('coverage_complete') is True and (declared or follow.get('coverage_complete') is True and ids <= actual):
            checked[sid].update(ids)
    known = set(expected)
    rows = []
    saved = {row['section_id']: row for row in sections}
    for section in plan or [{'id': row['section_id'], 'title': row.get('title'), 'kind': row.get('kind')} for row in sections]:
        sid = section['id']; item = saved.get(sid)
        count = len(expected.get(sid, set()))
        rounds=((item or {}).get('writing_quality') or {}).get('repair_rounds') or []
        last_repair=rounds[-1] if rounds else None
        rows.append({'section_id': sid, 'title': section.get('title', ''), 'kind': section.get('kind'),
            'candidate_saved': item is not None, 'revision_id': (item or {}).get('revision_id'),
            'blocks': count, 'provided_blocks': len(read.get(sid, set())), 'reviewed_blocks': len(checked.get(sid, set())),
            'latest_repair_accepted': last_repair.get('accepted') if last_repair else None,
            'latest_repair_reason': last_repair.get('reason') if last_repair else None,
            'review_complete': sid in known and count > 0 and checked[sid] == expected[sid]})
    return {'paper_hash': output.get('paper_hash'), 'report_matches_candidate': bound,
        'generation_complete': output.get('complete') is True,
        'saved_sections': len(saved), 'planned_sections': len(plan) if plan else len(saved),
        'blocks_total': sum(map(len, expected.values())), 'blocks_provided': sum(map(len, read.values())),
        'blocks_reviewed': sum(map(len, checked.values())), 'coverage_declared': review.get('coverage_complete') if bound else None,
        'cross_check_complete': bound and review.get('coherence_coverage', {}).get('complete') is True,
        'hard_blockers': len(hard_blockers(review)) if bound else None,
        'review_status': review.get('status', 'not_started') if bound else 'outdated' if review else 'not_started',
        'delivery_level': 'adopted_unverified_draft' if output.get('adoption') else
                          'model_reviewed_draft' if bound and review.get('status') == 'completed'
                          and review.get('coverage_complete') is True and not hard_blockers(review)
                          and review.get('coherence_coverage', {}).get('complete') is True
                          and expected and all(checked[sid] == expected[sid] for sid in expected)
                          else 'candidate_preview',
        'sections': rows}


def _budget(pid, task, rows, root, ids):
    from . import paper_work_budget, budget_usage
    from .expense_evidence import budget_currency
    original = db.loads(root['payload'], {}).get('budget_limit')
    limit = paper_work_budget.ceiling(pid, root['id'], original)
    used = budget_usage.charge_tasks(pid, ids)
    amounts = {key: 0. for key in ('recorded_estimates', 'inflight_reserved', 'unknown_reserved', 'unpriced_reserved', 'unverified_closure')}
    counts = {key: 0 for key in amounts}
    for row in rows:
        if row['status'] in budget_usage.EXCLUDED or row.get('group_id'):
            continue
        if row['status'] == 'manually_settled':
            key = 'unverified_closure' if row.get('unverified_closure') else 'recorded_estimates'
        elif row['cost'] is not None:
            key = 'recorded_estimates'
        elif row['status'] in ('pending', 'sent'):
            key = 'inflight_reserved'
        elif row['status'] == 'outcome_unknown':
            key = 'unknown_reserved'
        else:
            key = 'unpriced_reserved'
        amounts[key] += float(row['cost'] if row['cost'] is not None else row['reserved'])
        counts[key] += 1
    known = sum(amounts.values())
    return {'root_task_id': root['id'], 'limit': limit, 'occupied': used,
        'remaining': max(0., float(limit) - used) if limit is not None else None,
        'currency': budget_currency(pid), 'amounts': {key: round(value, 8) for key, value in amounts.items()},
        'counts': counts, 'groups_and_tools_occupation': round(max(0., used - known), 8),
        'basis': 'local_recorded_estimates_and_retained_holds_not_provider_invoice',
        'family_task_ids': ids}


def _forecast(rows, view):
    samples = {}
    for row in rows:
        if row['status'] != 'completed' or row.get('group_id') or type(row['cost']) not in (int, float) or not math.isfinite(row['cost']):
            continue
        samples.setdefault(row.get('stage') or 'other', []).append(row['cost'])
    pending = [row for row in view['sections'] if not row['candidate_saved']]
    units = {'draft': sum(row['kind'] != 'abstract_en' for row in pending),
             'translation': sum(row['kind'] == 'abstract_en' for row in pending)}
    parts = []
    for stage, count in units.items():
        values = samples.get(stage, [])
        parts.append({'stage': stage, 'remaining_units': count, 'sample_count': len(values),
            'estimate': round(count * sum(values) / len(values), 8) if values else 0. if count == 0 else None})
    # Review/revision fan-out depends on actual findings. Do not turn an unknown
    # number of future requests into a fabricated zero or a completion promise.
    return {'stages': parts, 'remaining_estimate': None,
        'known_generation_subtotal': sum(row['estimate'] or 0 for row in parts),
        'remaining_review_cost': None if view['delivery_level'] == 'candidate_preview' else 0,
        'basis': 'observed_family_request_estimates_partial_scope',
        'note': '起草按历史已完成请求估算；补读、修订及剩余审查次数尚不确定，不作为完成报价。'}


def status(pid, tid):
    from .paper_writing import require_task
    from .paper_work_budget import family
    task = require_task(pid, tid); output = db.loads(task.get('result'), {}) or {}
    payload = db.loads(task['payload'], {})
    root, ids = family(pid, task)
    placeholders = ','.join('?' for _ in ids)
    # The monitor never reads prompt blobs or runs source validation. Polling
    # must remain cheap even when the manuscript has hundreds of evidence items.
    with db.read_session():
        rows = db.rows('SELECT g.id,g.status,g.cost,g.reserved,g.created_at,g.task_id,m.group_id,'
            "COALESCE(json_extract(g.manifest,'$.writing_stage'),json_extract(g.manifest,'$.stage')) stage,"
            "json_extract(g.manifest,'$.expense_unverified_closure') unverified_closure "
            'FROM generation_runs g LEFT JOIN generation_billing_group_runs m ON m.run_id=g.id '
            'WHERE g.project_id=? AND g.task_id IN (' + placeholders + ') ORDER BY g.created_at,g.id', [pid, *ids])
        review_task = db.one("SELECT id,status,phase,progress,result FROM tasks WHERE project_id=? AND kind='write_paper_review' "
                            "AND json_extract(payload,'$.source_task_id')=? ORDER BY created_at DESC,rowid DESC LIMIT 1", (pid, tid))
        if review_task:
            partial = db.loads(review_task['result'], {}).get('whole_paper_review')
            if partial and partial.get('paper_hash') == output.get('paper_hash'):
                output = {**output, 'whole_paper_review': partial}
        view = coverage(output, payload.get('snapshot', {}).get('sections', []))
        budget = _budget(pid, task, rows, root, ids)
        tracked = review_task if review_task and review_task['status'] in ('queued', 'running') else task
        execution = db.one('SELECT last_semantic_progress_at FROM ai_task_execution WHERE task_id=?', (tracked['id'],)) or {}
        attempt = db.one('SELECT a.state,a.identity,a.created_at,d.last_transport_activity_at,d.terminal_blob '
            'FROM provider_attempts a JOIN request_intents i ON i.id=a.intent_id '
            'LEFT JOIN provider_attempt_details d ON d.attempt_id=a.id WHERE i.task_id=? '
            'ORDER BY a.created_at DESC,a.ordinal DESC LIMIT 1', (tracked['id'],))
        delta = db.one("SELECT MAX(c.created_at) at FROM stream_chunks c JOIN generation_runs g ON g.id=c.run_id WHERE g.task_id=? AND g.status IN ('pending','sent')", (tracked['id'],))
        completed = db.one("SELECT MAX(e.created_at) at FROM request_execution_events e JOIN request_intents i ON i.id=e.intent_id WHERE i.task_id=? AND e.event_type='persisted'", (tracked['id'],))
        recent = db.rows('SELECT stage,event_kind,status,duration_ms,created_at FROM ai_runtime_events WHERE task_id=? ORDER BY id DESC LIMIT 12', (tracked['id'],))
        from .provider_health import observe
        connection_health=observe(db.loads((attempt or {}).get('identity'),{})) if attempt else None
    now = time.time()
    active = tracked['status'] in ('queued', 'running')
    inflight = sum(row['status'] in ('pending', 'sent') for row in rows)
    transport_age = _age((attempt or {}).get('last_transport_activity_at'), now)
    content_age = _age((delta or {}).get('at'), now)
    valid_age = _age(execution.get('last_semantic_progress_at'), now)
    mode = ('queued' if tracked['status'] == 'queued' else
            'waiting_remote' if active and inflight and not (delta or {}).get('at') else
            'receiving_content' if active and inflight and content_age is not None else
            'local_processing' if active else 'stopped')
    from .paper_delivery_policy import status as delivery_status
    return {'schema': 'paper.operations.v1', 'task_id': tid, 'tracked_task_id': tracked['id'],
        'delivery':delivery_status(task,output),
        'status': tracked['status'], 'phase': tracked.get('phase'), 'attempt': task['attempt'],
        'coverage': view, 'budget': budget, 'forecast': _forecast(rows, view),
        'transport': {'mode': mode, 'inflight_requests': inflight, 'last_transport_age_seconds': transport_age,
            'last_content_age_seconds': content_age, 'last_valid_progress_age_seconds': valid_age,
            'last_completed_response_age_seconds': _age((completed or {}).get('at'), now),
            'terminal_received': bool((attempt or {}).get('terminal_blob')),
            'connection_activity_is_completion': False,
            'stalled': active and inflight > 0 and valid_age is not None and valid_age > 300},
        'local_timings': recent, 'checked_at': datetime.now(timezone.utc).isoformat(),
        'connection_health':connection_health,
        'model_requests_sent': 0, 'ledgers_changed': False}
