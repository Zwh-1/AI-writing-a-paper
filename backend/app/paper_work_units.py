"""Isolated durable unit checkpoints, fenced by the existing parent lease."""
from contextvars import ContextVar
from copy import deepcopy
from . import db
from .writing_agent.common import blob, unblob, digest

_UNIT = ContextVar('paper_work_unit', default=None)
VERSION = 'paper.work.unit.v2'


def current(task_id):
    unit = _UNIT.get()
    return unit if unit and unit['task_id'] == task_id else None


def _live(task):
    from .task_transitions import assert_current
    row = assert_current(task)
    if row['status'] != 'running':
        raise InterruptedError('单元所属整篇任务已停止，不能覆盖状态')


def load_output(task, default=None):
    unit = current(task['id'])
    if unit:
        saved = db.setting(unit['key'], {})
        return unblob(saved['checkpoint_ref']) if saved.get('checkpoint_ref') else deepcopy(unit['initial'])
    if default is not None:
        return db.loads(default, {}) or {}
    row = db.one('SELECT result FROM tasks WHERE id=? AND project_id=?', (task['id'], task['project_id']))
    return db.loads(row['result'], {}) or {} if row else {}


def save_output(task_id, output):
    unit = current(task_id)
    if not unit:
        return False
    with db.transaction():
        _live(unit['task'])
        saved = db.setting(unit['key'])
        if saved.get('lease_epoch') != unit['epoch'] or saved.get('state') != 'running':
            raise InterruptedError('单元租约已变化，旧执行者不能保存检查点')
        saved['checkpoint_ref'] = blob(output)
        saved['updated_at'] = db.now()
        db.set_setting(unit['key'], saved)
    return True


def patch_output(task, **changes):
    output = load_output(task)
    output.update(changes)
    if not save_output(task['id'], output):
        from .paper_writing import checkpoint
        checkpoint(task['id'], output)


def key(task, section_id, kind, identity):
    return 'paper_work_unit:' + digest([VERSION, task['project_id'], task['id'], section_id, kind, identity])


def execute(task, section_id, kind, identity, initial, operation, validate=None, *, draft_sections=None):
    unit_key = key(task, section_id, kind, identity)
    with db.transaction():
        _live(task)
        saved = db.setting(unit_key, {})
        if saved.get('state') == 'completed':
            result = unblob(saved['output_ref'])
            if validate:validate(result)
            return result
        if saved.get('state') == 'outcome_unknown':
            from .ai_runtime.receipts import acknowledged_run_ids
            from .provider import ProviderError
            identities=saved.get('request_ids',[])
            rows=[db.one('SELECT status,cost FROM generation_runs WHERE id=? AND task_id=?',
                         (identity,task['id'])) for identity in identities]
            acknowledged=acknowledged_run_ids(task)
            if (not identities or any(not row or row['status'] in ('pending','sent','completed_invalid') or
                (row['status']=='outcome_unknown' and identity not in acknowledged) or
                (row['status']=='completed' and row['cost'] is None)
                for identity,row in zip(identities,rows))):
                raise ProviderError('单元仍有未知远端结果，已保留检查点与预留，未自动重试',unknown=True)
        if saved.get('state') == 'running' and saved.get('parent_attempt') == task['attempt']:
            raise InterruptedError('同一执行代次的单元已有执行者')
        epoch = saved.get('lease_epoch', 0) + 1
        saved.update(version=VERSION, task_id=task['id'], project_id=task['project_id'],
                     section_id=section_id, kind=kind, input_hash=identity,
                     lease_epoch=epoch, parent_attempt=task['attempt'], state='running',
                     started_at=db.now(), updated_at=db.now())
        db.set_setting(unit_key, saved)
    unit = {'key': unit_key, 'task': task, 'task_id': task['id'], 'epoch': epoch,
            'initial': deepcopy(initial), 'section_id': section_id, 'kind':kind,
            'draft_sections':deepcopy(draft_sections)}
    token = _UNIT.set(unit)
    try:
        result = operation()
        if validate:validate(result)
        with db.transaction():
            _live(task)
            saved = db.setting(unit_key)
            if saved['lease_epoch'] != epoch or saved['state'] != 'running':
                raise InterruptedError('单元租约已变化，拒绝发布旧结果')
            saved.update(state='completed', output_ref=blob(result), updated_at=db.now())
            db.set_setting(unit_key, saved)
        return result
    except BaseException as error:
        # A successor's record is never overwritten; raw provider records stay
        # in their existing ledger even if the parent lease was lost.
        with db.transaction():
            saved = db.setting(unit_key, {})
            live = db.one('SELECT attempt,status FROM tasks WHERE id=?', (task['id'],))
            if (live and live['attempt'] == task['attempt'] and saved.get('lease_epoch') == epoch):
                saved.update(state='outcome_unknown' if getattr(error, 'unknown', False) else 'blocked',
                             updated_at=db.now(), error_type=type(error).__name__)
                saved['request_ids']=[row['id'] for row in db.rows("SELECT id FROM generation_runs WHERE task_id=? "
                    "AND json_valid(manifest) AND json_extract(manifest,'$.paper_work_unit_key')=?",
                    (task['id'],unit_key))]
                db.set_setting(unit_key, saved)
        raise
    finally:
        _UNIT.reset(token)


def checkpoint_seed(output, section_id):
    """Only resumable state for this section enters a unit's mutable namespace."""
    result = {'in_progress_section_id': section_id}
    for key in ('writing_flow_checkpoint', 'writing_candidate_checkpoint',
                'pending_chapter_candidate', 'project_understanding_checkpoint', 'invalid_output'):
        value = output.get(key)
        if isinstance(value, dict) and value.get('section_id') == section_id:
            result[key] = deepcopy(value)
    if 'local_argument_unit_recoveries' in output:
        result['local_argument_unit_recoveries'] = {
            section_id: deepcopy(output['local_argument_unit_recoveries'].get(section_id, {}))}
    return result
