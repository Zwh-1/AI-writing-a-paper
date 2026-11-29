"""Resume the original plan task and ledger; never clone paid planning work."""
from . import db,security
from .writing_agent.common import fail
KINDS={'paper_plan','paper_plan_review','paper_plan_prepare','paper_plan_check'}


@db.atomic
def resume(pid,tid,body):
    security.require_project(pid)
    task=db.one('SELECT * FROM tasks WHERE id=? AND project_id=?',(tid,pid))
    if not task or task['kind'] not in KINDS:fail('PLAN_TASK_UNKNOWN','规划任务不存在',404)
    if task['status'] not in ('failed','budget_blocked','cancelled','outcome_unknown','incomplete'):
        fail('PLAN_TASK_NOT_RESUMABLE','当前规划任务不能恢复',409)
    unknown=db.rows("SELECT id,status FROM generation_runs WHERE task_id=? AND status IN ('pending','sent','outcome_unknown','completed_invalid')",(tid,))
    if unknown:fail('PLAN_REMOTE_OUTCOME_UNKNOWN','请先核对已有请求；恢复不会自动重复发送远端结果不明的阶段',409,runs=unknown)
    payload=db.loads(task['payload'],{})
    if 'plan_timeout_seconds' in body:
        timeout=body['plan_timeout_seconds']
        if type(timeout) not in (int,float) or not 60<=timeout<=86400:fail('PLAN_TIME_LIMIT_INVALID','自动执行时限须为60至86400秒')
        payload['plan_timeout_seconds']=timeout
    if 'provider_profile' in body:
        if body['provider_profile'] not in ('primary','gpt'):fail('PLAN_PROVIDER_REQUIRED','接口选择无效')
        payload['provider_profile']=body['provider_profile']
    if 'budget_limit' in body:
        from .summary_billing import finite
        from .budget_usage import charge_tasks,charge
        budget=body['budget_limit'];project=security.require_project(pid)
        scope=payload.get('planning_budget_scope_id',tid)
        used=charge_tasks(pid,[],manifest_scope=('paper_plan_budget_scope',scope))
        if not finite(budget) or budget<=used or budget>used+max(0,project['budget']-charge(pid))+1e-9:
            fail('PLAN_BUDGET_LIMIT','新的共享上限须覆盖已用费用且不得超过项目可用额度')
        payload['budget_limit']=budget;db.set_setting('paper_plan_budget:'+scope,budget)
    db.execute("UPDATE tasks SET status='queued',attempt=attempt+1,cancel_requested=0,error=NULL,lease_until=NULL,payload=?,updated_at=? WHERE id=? AND attempt=?",(db.dumps(payload),db.now(),tid,task['attempt']))
    return db.one('SELECT * FROM tasks WHERE id=?',(tid,))
