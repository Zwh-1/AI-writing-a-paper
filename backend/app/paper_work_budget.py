"""Audited amendments of one manuscript family's authorized work ceiling."""
from math import isfinite
from fastapi import HTTPException
from . import db, security, budget_usage


def _amount(value):
    return type(value) in (int, float) and isfinite(value) and value > 0


def ceiling(pid, root_id, original):
    record = db.setting('paper_work_budget:' + root_id)
    if record is None:
        return original
    if (not isinstance(record, dict) or record.get('project_id') != pid
            or record.get('root_task_id') != root_id or record.get('original_limit') != original
            or not _amount(record.get('limit')) or record['limit'] < original
            or not record.get('authorization_note')):
        raise HTTPException(409, '整篇工作预算变更记录不完整，请核对原始授权')
    return record['limit']


def family(pid, task):
    current = task
    seen = set()
    while True:
        if current['id'] in seen or len(seen) >= 64:
            raise HTTPException(409, '整篇修订链无效')
        seen.add(current['id'])
        payload = db.loads(current['payload'], {})
        parent_id = payload.get('revision_source_task_id')
        if not parent_id:
            root = current
            break
        parent = db.one('SELECT * FROM tasks WHERE project_id=? AND id=? AND kind=?', (pid, parent_id, 'write_paper'))
        parent_result = db.loads(parent.get('result'), {}) if parent else {}
        if (not parent or parent['status'] != 'succeeded' or not parent_result.get('complete')
                or parent_result.get('superseded_by_task_id') != current['id']
                or parent_result.get('paper_hash') != payload.get('source_paper_hash')):
            raise HTTPException(409, '整篇修订链与冻结候选不一致')
        current = parent
    ids = {root['id']}
    frontier = {root['id']}
    while True:
        found=set();ordered=sorted(frontier)
        # Indexed projections avoid materializing all historical source text.
        for offset in range(0,len(ordered),200):
            group=ordered[offset:offset+200];marks=','.join('?' for _ in group)
            for field in ('revision_source_task_id','source_task_id','writing_task_id'):
                found.update(row['id'] for row in db.rows("SELECT id FROM tasks WHERE project_id=? AND json_valid(payload) "
                    "AND json_extract(payload,'$."+field+"') IN ("+marks+")",[pid,*group]))
            found.update(row['task_id'] for row in db.rows("SELECT DISTINCT task_id FROM generation_runs WHERE project_id=? "
                "AND json_valid(manifest) AND json_extract(manifest,'$.writing_task_id') IN ("+marks+") AND task_id IS NOT NULL",[pid,*group]))
        frontier=found-ids
        if not frontier:break
        ids.update(frontier)
    return root, sorted(ids)


@db.atomic
def amend(pid, tid, body):
    from .paper_writing import require_task, paper_hash
    project = security.require_project(pid)
    task = require_task(pid, tid)
    output = db.loads(task.get('result'), {})
    incomplete=(body.get('allow_incomplete_candidate') is True
        and bool(output.get('paper_sections')) and task['status'] in ('failed','cancelled','budget_blocked','incomplete'))
    completed=task['status']=='succeeded' and output.get('complete')
    if (not (completed or incomplete) or output.get('adoption') or output.get('superseded_by_task_id')):
        raise HTTPException(409, '请在已完成或明确暂停于检查点、未采用且无后续任务的最新候选上修改工作预算')
    expected=paper_hash(output)
    if incomplete and output.get('complete') and output.get('paper_hash')!=expected:
        raise HTTPException(409,'完整候选哈希不一致，未修改工作预算')
    submitted=body.get('checkpoint_hash') if incomplete else body.get('paper_hash')
    if submitted != expected or not incomplete and output.get('paper_hash') != expected:
        raise HTTPException(409, '候选版本已变化，未修改工作预算')
    note = body.get('authorization_note')
    if body.get('acknowledge_budget_change') is not True or not isinstance(note, str) or not 12 <= len(note.strip()) <= 4000:
        raise HTTPException(422, '预算变更须明确确认并记录至少12字的授权依据')
    root, ids = family(pid, task)
    original = db.loads(root['payload'], {}).get('budget_limit')
    if not _amount(original):
        raise HTTPException(409, '原始整篇工作预算无效')
    previous = ceiling(pid, root['id'], original)
    if body.get('expected_limit') != previous:
        raise HTTPException(409, '整篇工作预算已变化，请刷新后重试')
    limit = body.get('limit')
    if not _amount(limit) or limit <= previous or limit > project['budget']:
        raise HTTPException(422, '新工作预算须高于原上限且不超过项目总预算')
    placeholders = ','.join('?' for _ in ids)
    if db.one("SELECT id FROM tasks WHERE id IN (" + placeholders + ") AND status IN ('queued','running') LIMIT 1", ids):
        raise HTTPException(409, '整篇关联任务仍在执行，请在空闲时修改工作预算')
    if db.one("SELECT id FROM generation_runs WHERE task_id IN ("+placeholders+") AND status IN ('pending','sent') LIMIT 1",ids):
        raise HTTPException(409,'整篇关联请求仍在执行，未修改工作预算')
    occupied = budget_usage.charge_tasks(pid, ids)
    if occupied > limit:
        raise HTTPException(422, '新上限低于包含未知预留的现有预算占用')
    from .writing_agent.common import blob
    before = db.setting('paper_work_budget:' + root['id'])
    record = {'project_id': pid, 'root_task_id': root['id'], 'original_limit': original,
              'limit': limit, 'authorization_note': note.strip(), 'previous_limit': previous,
              'previous_record_blob': blob(before) if before else None, 'source_task_id': tid,
              'paper_hash': output.get('paper_hash'), 'checkpoint_hash':expected,
              'candidate_complete':bool(output.get('complete')), 'family_task_ids': ids,
              'occupied_at_amendment': occupied, 'created_at': db.now()}
    db.set_setting('paper_work_budget:' + root['id'], record)
    db.audit(pid, 'whole_paper_work_budget_amended', record)
    return {**record, 'remaining': round(limit - occupied, 8), 'model_request': False,
            'fee_settlement': False, 'ledgers_changed': False}
