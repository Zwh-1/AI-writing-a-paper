"""Idempotent recovery of saved autopilot work, without replaying unknown requests."""
from fastapi import HTTPException
from . import db

KINDS=frozenset({'materials_rules_autopilot','autopilot_exception_repair'})
ACTIVE=frozenset({'queued','running'})
RESUMABLE=frozenset({'failed','budget_blocked','cancelled','outcome_unknown','incomplete'})


def payload(task):
    value=task.get('payload')
    return db.loads(value,{}) if isinstance(value,str) else value or {}


def scope(task):
    # Financial/publishing controls can be explicitly updated by the start form;
    # sources, selected rule IDs and the original request still define the work.
    return {k:v for k,v in payload(task).items() if k not in ('resume_task_id','recovery_origin_task_id','budget_limit','auto_publish')}


def origin(task):
    p=payload(task)
    return p.get('recovery_origin_task_id') or p.get('resume_task_id') or task['id']


def linked(task):
    # Every saved URL in a recovery chain follows the authoritative root link.
    # Keep project, workflow and frozen scope checks when resolving that pointer.
    keys=list(dict.fromkeys([origin(task),task['id']]))
    for key in keys:
        stored=db.setting('task_recovery:'+key,{})
        target=db.one('SELECT * FROM tasks WHERE id=? AND project_id=? AND kind=?',
                      (stored.get('task_id'),task['project_id'],task['kind']))
        if target and target['id']!=task['id'] and scope(target)==scope(task):return target
    return None


def active(task):
    rows=db.rows("SELECT * FROM tasks WHERE project_id=? AND kind=? AND status IN ('queued','running') AND cancel_requested=0 ORDER BY CASE status WHEN 'running' THEN 0 ELSE 1 END,created_at,id",(task['project_id'],task['kind']))
    return next((row for row in rows if scope(row)==scope(task)),None)


def unresolved(pid):
    return db.rows("SELECT g.* FROM generation_runs g LEFT JOIN generation_billing_group_runs m ON m.run_id=g.id WHERE g.project_id=? AND g.status NOT IN ('rejected','failed_before_send') AND m.run_id IS NULL AND (g.status IN ('pending','sent','outcome_unknown') OR g.cost IS NULL) ORDER BY g.created_at,g.id",(pid,))


def blocking_runs(pid,executing_task=None):
    rows=unresolved(pid)
    if not executing_task or executing_task['status'] not in ACTIVE:return rows
    def own_request(run):
        if run['status'] not in ('pending','sent'):return False
        identity=run['task_id'];seen=set()
        while identity and identity not in seen and len(seen)<64:
            if identity==executing_task['id']:return True
            seen.add(identity)
            owner=db.one('SELECT id,project_id,parent_task_id,payload FROM tasks WHERE id=?',(identity,))
            if not owner or owner['project_id']!=pid:return False
            identity=owner.get('parent_task_id') or payload(owner).get('parent_task_id')
        return False
    return [row for row in rows if not own_request(row)]


def blockers(pid,executing_task=None):
    from .expense_evidence import policy
    if not policy(pid)['block_on_unresolved']:return []
    rows=blocking_runs(pid,executing_task)
    if not rows:return []
    return [{'kind':'expense_evidence','request_count':len(rows),'reserved':round(sum(float(r['reserved'] or 0) for r in rows),6),
             'message':f'本项目有 {len(rows)} 笔请求费用尚未核实；已保留结果，新增收费请求受费用策略限制。未知请求不会自动重发。'}]


def describe(task):
    from . import summary_billing
    target=active(task) or linked(task)
    executing=target if target and target['status'] in ACTIVE else task if task['status'] in ACTIVE else None
    reasons=blockers(task['project_id'],executing)
    details=[]
    if reasons:
        from .provider_identity import effective
        for run in blocking_runs(task['project_id'],executing)[:20]:
            meta=db.loads(run['manifest'],{});identity=effective(run)['effective']
            details.append({'id':run['id'],'status':run['status'],'reserved':run['reserved'],'created_at':run['created_at'],
                            'material_name':meta.get('material_file_name'),'stage':meta.get('stage'),
                            'model':identity.get('model'),'currency':identity.get('currency'),
                            'remote_response_id_available':bool(run.get('remote_id'))})
    return {'origin_task_id':origin(task),'task':{k:target.get(k) for k in ('id','status','phase','error')} if target else None,
            'blockers':reasons,'requests':details,'budget':summary_billing.budget(task['project_id']),
            'preserved_results':{'saved_summaries':db.one('SELECT COUNT(*) n FROM material_summaries m JOIN files f ON f.id=m.file_id WHERE f.project_id=? AND f.active=1',(task['project_id'],))['n'],
                'saved_part_files':db.one('SELECT COUNT(DISTINCT m.file_id) n FROM material_summary_parts m JOIN files f ON f.id=m.file_id WHERE f.project_id=? AND f.active=1',(task['project_id'],))['n'],
                'existing_rule_decisions':db.one("SELECT COUNT(*) n FROM rules WHERE project_id=? AND state IN ('confirmed','machine_verified','reference_only','rejected')",(task['project_id'],))['n']},
            'billing_check':db.setting('autopilot_billing_check:'+origin(task))}



def link(task,target):
    value={'task_id':target['id'],'origin_task_id':origin(task),'updated_at':db.now()}
    db.set_setting('task_recovery:'+task['id'],value)
    if origin(task)!=task['id']:db.set_setting('task_recovery:'+origin(task),value)


@db.atomic
def resume(tid):
    from . import tasks,security
    task=db.one('SELECT * FROM tasks WHERE id=?',(tid,))
    if not task or task['kind'] not in KINDS:raise HTTPException(404,'托管任务不存在')
    security.require_project(task['project_id'])
    if task['status'] in ACTIVE:return task
    if task['status'] not in RESUMABLE:raise HTTPException(409,'任务当前不可恢复')
    target=active(task)
    reasons=blockers(task['project_id'])
    if not target and task['status']=='budget_blocked' and reasons:return task
    if not target:
        saved=linked(task)
        # Repeated clicks while the same billing condition remains must not create attempts.
        if saved and saved['status']=='budget_blocked' and reasons:target=saved
    if target:
        link(task,target)
        return target
    p={**payload(task),'resume_task_id':task['id'],'recovery_origin_task_id':origin(task)}
    # These are per-workflow permissions, not implicit authorization to resend old unknown calls.
    target=tasks.enqueue(task['project_id'],task['kind'],p)
    result=task.get('result');result=db.loads(result,{}) if isinstance(result,str) else result or {}
    result={**result,'complete':False,'recovery_origin_task_id':origin(task)}
    if reasons:
        result={**result,'pause_kind':'expense_evidence','pause_reason':reasons[0]['message']}
        db.execute("UPDATE tasks SET status='budget_blocked',execution_state='budget_blocked',acceptance_state='blocked',phase=?,error=?,result=?,updated_at=? WHERE id=? AND status='queued'",('已保留结果，等待费用核实后继续',reasons[0]['message'],db.dumps(result),db.now(),target['id']))
        target=db.one('SELECT * FROM tasks WHERE id=?',(target['id'],))
    else:
        db.execute("UPDATE tasks SET result=?,phase=?,updated_at=? WHERE id=? AND status='queued'",(db.dumps(result),'已保留结果，恢复未完成范围等待执行',db.now(),target['id']))
        target=db.one('SELECT * FROM tasks WHERE id=?',(target['id'],))
    link(task,target)
    db.audit(task['project_id'],'autopilot_recovery_requested',{'source_task_id':tid,'task_id':target['id'],'status':target['status'],'unknown_requests_resent':False})
    return target


def billing_profile(run):
    """Query only a configured account matching the historical request identity."""
    from . import provider,material_summary,provider_identity,model_routing
    from .summary_billing import key_hash
    meta=db.loads(run['manifest'],{})
    profiles=['material-summary','primary','gpt-fallback'] if meta.get('purpose')=='material_summary' else ['primary','material-summary','gpt-fallback']
    for profile in profiles:
        try:
            if profile=='material-summary':context=material_summary.scope()
            elif profile=='gpt-fallback':
                cfg,key=model_routing.snapshot();context=provider.request_scope(cfg,key)
            else:context=provider.request_scope(provider.config(),provider.get_key())
            with context:
                cfg=provider.config();key=provider.get_key()
                if key and provider_identity.matches(run,cfg,key_hash(key)):return profile
        except Exception:continue
    return None


def reconcile_billing(tid):
    """Read remote evidence outside any SQLite write transaction; no manual closure."""
    from . import security
    task=db.one('SELECT * FROM tasks WHERE id=?',(tid,))
    if not task or task['kind'] not in KINDS:raise HTTPException(404,'托管任务不存在')
    security.require_project(task['project_id'])
    if not blockers(task['project_id']):return None
    from .ai_runtime.fanout import singleflight
    return singleflight(('autopilot-billing-check',task['project_id'],origin(task)),lambda:_reconcile_billing(task))


def _reconcile_billing(task):
    import time
    from datetime import datetime
    from . import request_receipts,summary_billing,security
    pid=task['project_id'];rows=unresolved(pid);signature=[(r['id'],r['status'],r['cost'],r['reserved']) for r in rows]
    key='autopilot_billing_check:'+origin(task);old=db.setting(key)
    if old and old.get('signature')==[list(item) for item in signature]:
        try:
            if time.time()-datetime.fromisoformat(old['checked_at']).timestamp()<60:return old
        except (KeyError,ValueError,TypeError):pass
    attempts=[];profiles=set()
    for run in rows[:20]:
        if run['status'] in ('pending','sent'):
            attempts.append({'kind':'receipt','run_id':run['id'],'recovered':False,'reason':'请求仍在执行或等待发送确认，未并发查询或重新发送'});continue
        if run['status']=='outcome_unknown':
            try:value=request_receipts.lookup(run['id'])
            except Exception as error:value={'recovered':False,'reason':security.redact(error.detail if isinstance(error,HTTPException) else str(error))}
            attempts.append({'kind':'receipt','run_id':run['id'],**value})
        profile=billing_profile(run)
        if profile:profiles.add(profile)
        else:attempts.append({'kind':'account_bill','run_id':run['id'],'reconciled':False,'reason':'未找到与这笔历史请求匹配的当前接口账号；未查询其他账号账单'})
    for profile in sorted(profiles):
        try:value=summary_billing.reconcile(pid,profile)
        except Exception as error:value={'reconciled':False,'reason':security.redact(error.detail if isinstance(error,HTTPException) else str(error))}
        attempts.append({'kind':'account_bill','profile':profile,**{k:value[k] for k in ('reconciled','reason','amount') if k in value}})
    remaining=blockers(pid)
    result={'checked_at':db.now(),'signature':signature,'attempts':attempts,'remaining_requests':remaining[0]['request_count'] if remaining else 0,
            'message':'核对完成，费用阻塞已解除，正在恢复未完成范围' if not remaining else '自动核对仍无法确认这笔费用；请在费用与账单中登记逐请求凭证，或由你明确登记无法核实的调用结转。',
            'new_generation_requests':0,'manually_closed':False}
    db.set_setting(key,result)
    db.audit(pid,'autopilot_billing_recovery_checked',{'task_id':task['id'],'remaining_requests':result['remaining_requests'],'new_generation_requests':0,'manually_closed':False})
    return result
