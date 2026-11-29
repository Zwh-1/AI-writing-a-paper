"""Freeze source snapshots before planning; execution never silently swaps them."""
from . import db
from .writing_agent.common import digest, fail


def assert_current(pid):
    from .writing_live import repository_status
    status=repository_status(pid)
    if status.get('changed'):fail('PLAN_SOURCE_CHANGED','绑定项目在计划固定后已有变化，请先建立采用新快照的规划候选',409,snapshot_id=status.get('snapshot_id'),changed_files=status.get('changed_files',[])[:30])


def freeze(task):
    from . import paper_plans as plans
    from .writing_live import refresh_repository
    body=db.loads(task['payload'],{})
    result=db.loads((db.one('SELECT result FROM tasks WHERE id=?',(task['id'],)) or {}).get('result'),{})
    if result.get('plan_initial_inputs') or result.get('plan_stages'):
        assert_current(task['project_id']);return
    if digest(plans.basis(task['project_id']))!=digest(body['basis']):fail('PLAN_VERSION_CONFLICT','规划前的研究范围或目录已变化',409)
    refreshed=refresh_repository(task['project_id'])
    if refreshed.get('refreshed'):
        body['basis']=plans.basis(task['project_id'])
        with db.transaction():
            from .task_transitions import assert_current as assert_task
            assert_task(task)
            db.execute('UPDATE tasks SET payload=? WHERE id=?',(db.dumps(body),task['id']))
        task['payload']=db.dumps(body)
