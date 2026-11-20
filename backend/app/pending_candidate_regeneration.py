"""Explicitly archive an incompatible pending draft before native regeneration."""
from copy import deepcopy
import hashlib
from fastapi import HTTPException
from . import db, security
from .writing_agent.common import blob


def regenerate(pid, tid, body):
    from . import paper_writing as paper
    from .writing_flow import completed_stage_candidate
    task = paper.require_task(pid, tid)
    output = db.loads(task['result'], {})
    payload = db.loads(task['payload'], {})
    sid, expected = body.get('section_id'), body.get('checkpoint_blob')
    if body.get('acknowledge_possible_duplicate_charge') is not True:
        raise HTTPException(422, '重新生成可能产生新的费用；必须明确确认，原请求和预留仍保留')
    reason = body.get('reason', '')
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 2000:
        raise HTTPException(422, '请说明当前待审章节为什么需要重新生成')
    marker = output.get('writing_candidate_checkpoint') or {}
    if not marker:
        previous = next((row for row in reversed(output.get('pending_candidate_regenerations', []))
                         if row.get('section_id') == sid and row.get('checkpoint_blob') == expected), None)
        if previous:
            return {**previous, 'idempotent_replay': True, 'requires_resume': True}
    if task['status'] != 'failed' or 'CANDIDATE_REVALIDATION_REQUIRED' not in (task.get('error') or ''):
        raise HTTPException(409, '仅因来源范围改变而停止的待审候选可通过此入口重新生成')
    if output.get('complete') or output.get('adoption') or output.get('superseded_by_task_id'):
        raise HTTPException(409, '完整、已采用或已有后续修订的候选不能在此重置')
    completed = {row['section_id'] for row in output.get('paper_sections', [])}
    pending = next((value for value in payload['generation_order'] if value not in completed), None)
    if not sid or sid != pending or sid in completed:
        raise HTTPException(409, '仅能重新生成当前尚未保存的章节')
    if not expected or marker.get('section_id') != sid or marker.get('candidate_blob') != expected:
        raise HTTPException(409, '待审候选已变化，请重新核对候选定位')
    if db.one("SELECT id FROM generation_runs WHERE task_id=? AND status IN ('pending','sent') LIMIT 1", (tid,)):
        raise HTTPException(409, '仍有本地在途请求，未重新生成')
    acknowledged = set(payload.get('acknowledged_run_ids', []))
    if any(row['id'] not in acknowledged for row in db.rows(
            "SELECT id FROM generation_runs WHERE task_id=? AND status='outcome_unknown'", (tid,))):
        raise HTTPException(409, '仍有未确认重复计费风险的未知请求，费用记录未更改')
    section = next(row for row in payload['snapshot']['sections'] if row['id'] == sid)
    if completed_stage_candidate(task, section, stage='candidate_quality_review') is None:
        raise HTTPException(409, '无法核对原待审候选的不可变记录')
    if hashlib.sha256(security.safe_object(expected).read_bytes()).hexdigest() != expected:
        raise HTTPException(409, '原待审候选的不可变记录哈希不一致')
    paper.validate_request(task)
    intent = payload.get('generation_intent_revision', 0)
    if type(intent) is not int or intent < 0:
        raise HTTPException(409, '生成意图版本无效，未修改任务')
    archive = blob({'task_payload': deepcopy(payload), 'task_result': deepcopy(output)})
    removed = {}
    for key in ('writing_candidate_checkpoint', 'writing_flow_checkpoint',
                'pending_chapter_candidate', 'invalid_output'):
        value = output.get(key)
        if isinstance(value, dict) and value.get('section_id') == sid:
            removed[key] = output.pop(key)
    payload['generation_intent_revision'] = intent + 1
    receipt = {'section_id': sid, 'checkpoint_blob': expected, 'previous_state_blob': archive,
               'generation_intent_revision': intent + 1, 'at': db.now(), 'reason': reason.strip(),
               'archived_checkpoint_fields': list(removed), 'model_request_sent': False,
               'human_review': 'pending', 'semantic_review': 'pending'}
    output.setdefault('pending_candidate_regenerations', []).append(receipt)
    db.execute('UPDATE tasks SET payload=?,result=?,updated_at=? WHERE id=?',
               (db.dumps(payload), db.dumps(output), db.now(), tid))
    db.audit(pid, 'pending_paper_candidate_regeneration_authorized', {'task_id': tid, **receipt})
    return {**receipt, 'requires_resume': True, 'idempotent_replay': False}
