"""Author-facing whole-paper plan operations; GET never invokes a model."""
from fastapi import APIRouter, Request
from . import db, security, paper_plans as plans
from .writing_agent.common import fail
from .paper_plan_models import COMPILER, PROTOCOL
router=APIRouter()
PREFIX='/projects/{pid}/paper-plans'


def _queue(pid,kind,body,request,plan=None):
    from . import tasks, summary_billing
    from .budget_usage import charge_tasks
    from .paper_writing import config_for
    from .writing_agent.common import digest
    security.require_project(pid)
    if kind=='paper_plan':
        from .outline_binding import projection
        projection(pid,True)
    request_key=request.headers.get('idempotency-key')
    request_hash=digest([kind,body,plan['id'] if plan else None])
    if request_key:
        previous=db.one('SELECT * FROM tasks WHERE project_id=? AND idempotency_key=?',(pid,request_key))
        if previous:
            if db.loads(previous['payload'],{}).get('paper_plan_request_hash')!=request_hash:fail('PLAN_IDEMPOTENCY_CONFLICT','同一标识不能对应不同规划输入',409)
            return previous
    duplicate=db.one("SELECT * FROM tasks WHERE project_id=? AND kind=? AND json_extract(payload,'$.paper_plan_request_hash')=? AND status IN ('queued','running') ORDER BY created_at DESC LIMIT 1",(pid,kind,request_hash))
    if duplicate:return duplicate
    unresolved=db.one("SELECT g.task_id FROM generation_runs g JOIN tasks t ON t.id=g.task_id WHERE g.project_id=? AND t.kind IN ('paper_plan','paper_plan_review','paper_plan_prepare','paper_plan_check') AND g.status IN ('pending','sent','outcome_unknown') LIMIT 1",(pid,))
    if unresolved:fail('PLAN_REMOTE_OUTCOME_UNKNOWN','已有规划请求的远端结果尚未核清，请先处理原任务，未创建重复请求',409,task_id=unresolved['task_id'])
    route=body.get('provider_profile','primary');cfg,key=config_for(route,pid)
    if not key or not cfg.get('model') or cfg.get('enabled') is False:fail('PLAN_PROVIDER_REQUIRED','请先配置可用的论文模型接口')
    reservation,_=summary_billing.request_reservation(cfg,'','')
    available=summary_billing.budget(pid,reservation)['available']
    from .paper_plan_governance import original as scope_original,check_progress
    parent=plan or (plans.get(pid,body['parent']) if body.get('parent') else None)
    original=scope_original(pid,parent)
    if 'source_rebuild' in body and type(body['source_rebuild']) is not bool:fail('PLAN_MODE_INVALID','来源重建选项须为布尔值')
    if kind=='paper_plan':check_progress(original.get('planning_budget_scope_id'),pid,body.get('source_rebuild') is True)
    scope=original.get('planning_budget_scope_id') or db.uid()
    used=charge_tasks(pid,[],manifest_scope=('paper_plan_budget_scope',scope))
    old_limit=db.setting('paper_plan_budget:'+scope,original.get('budget_limit'))
    requested=body.get('budget_limit',old_limit if old_limit is not None else available)
    if not summary_billing.finite(requested) or requested<=0 or ('budget_limit' in body or old_limit is None) and requested>available+used+1e-9:
        fail('PLAN_BUDGET_LIMIT','规划预算必须为正数，且不能超过本范围已用费用加项目可用预算')
    if used+reservation>requested+1e-9:fail('PLAN_BUDGET_LIMIT','共享规划预算不足以预留下一次请求，已保留完成步骤',409,used=used,limit=requested)
    if body.get('mode','outline') not in plans.MODES:fail('PLAN_MODE_INVALID','未知规划模式')
    instruction=body.get('instruction','')
    if not isinstance(instruction,str) or len(instruction)>20000:fail('PLAN_INSTRUCTION_INVALID','规划要求最多20000字')
    payload={k:body[k] for k in ('instruction','mode','parent','evidence_ids','preparation_ids','section_id','base_revision_id','source_rebuild') if k in body}
    timeout=body.get('plan_timeout_seconds',original.get('plan_timeout_seconds',7200))
    if type(timeout) not in (int,float) or not 60<=timeout<=86400:fail('PLAN_TIME_LIMIT_INVALID','自动执行时限须为60至86400秒')
    payload.update(max_no_progress=original.get('max_no_progress',3),plan_timeout_seconds=timeout,paper_plan_request_hash=request_hash,provider_profile=route,budget_limit=requested,basis=plans.basis(pid),
        planning_budget_scope_id=scope,max_plan_requests=original.get('max_plan_requests',512))
    if plan:payload.update(plan_revision=plan['id'],paper_plan_revision=plan['id'],paper_plan_compiler=COMPILER)
    with db.transaction():
        duplicate=db.one("SELECT * FROM tasks WHERE project_id=? AND kind=? AND json_extract(payload,'$.paper_plan_request_hash')=? AND status IN ('queued','running') ORDER BY created_at DESC LIMIT 1",(pid,kind,request_hash))
        if duplicate:return duplicate
        result=tasks.enqueue(pid,kind,payload,key=request_key)
        db.set_setting('paper_plan_budget:'+scope,requested)
        db.set_setting('paper_plan_required:'+pid,True)
    return result


@router.get(PREFIX)
def listing(pid):
    security.require_project(pid)
    from .outline_binding import projection
    author=projection(pid)
    from .paper_plan_runtime import readiness,progress
    rows=db.rows('SELECT id,parent_id,state,mode,content_hash,task_id,created_at,accepted_at FROM paper_plan_revisions WHERE project_id=? ORDER BY created_at DESC,rowid DESC LIMIT 40',(pid,))
    active=plans.current(pid)
    latest=plans.get(pid,rows[0]['id']) if rows else None
    tasks=db.rows("SELECT id,kind,status,phase,progress,error,result FROM tasks WHERE project_id=? AND kind IN ('paper_plan','paper_plan_review','paper_plan_prepare','paper_plan_check') ORDER BY created_at DESC LIMIT 8",(pid,))
    for row in tasks:row['result']=db.loads(row['result'],{})
    status=None;conflict=None
    if active:
        try:plans.validate_current(pid);status=readiness(pid,active)
        except __import__('fastapi').HTTPException as error:conflict=error.detail
    return {'author_outline':author and {'revision_id':author['id'],'state':author['state']},'head':plans.head(pid),'current':active,'latest':latest,'revisions':rows,'tasks':tasks,
            'readiness':status,'progress':progress(pid,active) if active else None,'conflict':conflict,'required':db.setting('paper_plan_required:'+pid,False),
            'compiler':COMPILER,'protocol':PROTOCOL,
            'estimate':__import__('app.paper_plan_governance',fromlist=['estimate']).estimate(pid,latest['content'] if latest else None),
            'partial_checkpoints':db.rows("SELECT id,section_id,created_at FROM paper_plan_execution WHERE project_id=? AND plan_revision=? AND state='partial_checked' ORDER BY created_at DESC,rowid DESC LIMIT 100",(pid,(active or {}).get('id'))),
            'preparation_receipts':db.rows('SELECT preparation_id,state,result FROM paper_plan_preparation WHERE project_id=? AND plan_revision=?',(pid,(latest or {}).get('id')))}


@router.get(PREFIX+'/catalogue')
def catalogue(pid):
    from .paper_plan_generation import catalogue
    return catalogue(pid)


@router.post(PREFIX)
def create(pid,body:dict,request:Request):
    security.require_project(pid)
    if 'content' in body:
        candidate=plans.create(pid,body['content'],mode=body.get('mode','outline'),parent=body.get('parent'))
        db.set_setting('paper_plan_required:'+pid,True)
        return candidate
    return _queue(pid,'paper_plan',body,request)


@router.get(PREFIX+'/{revision}')
def read(pid,revision):return plans.get(pid,revision)


@router.post(PREFIX+'/{revision}/changes')
def changes(pid,revision,body:dict):
    if 'expected_head' in body and (plans.head(pid) or {}).get('revision_id')!=body['expected_head']:fail('PLAN_VERSION_CONFLICT','编辑期间采用版本已变化，已保留本地调整，请先比较新版本',409)
    return plans.change(pid,revision,body.get('content'),body.get('base_hash'),reason=body.get('reason','作者调整'))


@router.post(PREFIX+'/{revision}/validate')
def validate(pid,revision,body:dict,request:Request):
    plan=plans.get(pid,revision)
    plans.structural(pid,plan['content'])
    plan=plans.review_candidate(pid,revision)
    if plan['state']=='validated' and plan['validation'].get('content_hash')==plan['content_hash']:
        plans.validate_lineage(pid,plan['lineage'],remote=True)
        return {'plan_revision':plan['id'],'state':'validated','reused_existing_review':True}
    return _queue(pid,'paper_plan_review',body,request,plan)


@router.post(PREFIX+'/{revision}/accept')
def accept(pid,revision,body:dict,request:Request):
    from .outline_binding import projection
    projection(pid,True)
    return plans.accept(pid,revision,body.get('expected_head'),request.headers.get('idempotency-key') or 'accept:'+revision)


@router.post(PREFIX+'/{revision}/prepare')
def prepare(pid,revision,body:dict,request:Request):
    return _queue(pid,'paper_plan_prepare',body,request,plans.get(pid,revision))


@router.post(PREFIX+'/{revision}/execution-preview')
def preview(pid,revision):
    from .paper_plan_runtime import readiness,dependencies,semantic_hash,section_tasks
    plan=plans.validate_current(pid,revision)
    state=readiness(pid,plan)
    sections=sorted({n['section_id'] for n in plan['content']['nodes']})
    return {**state,'plan_revision':revision,'sections':[{'section_id':sid,'dependencies':sorted(dependencies(plan,sid)),
            'semantic_hash':semantic_hash(plan,sid),'tasks':len(section_tasks(plan,sid))} for sid in sections],
            'estimate':__import__('app.paper_plan_governance',fromlist=['estimate']).estimate(pid,plan['content'])}


@router.post(PREFIX+'/{revision}/check-body')
def check_body(pid,revision,body:dict,request:Request):
    plan=plans.validate_current(pid,revision);section=security.require_section(body.get('section_id'))
    if section['project_id']!=pid:fail('PLAN_SECTION_FOREIGN','小节不属于当前项目',404)
    if not section['current_revision_id']:fail('PLAN_BODY_MISSING','请先保存需要核对的正文')
    return _queue(pid,'paper_plan_check',{**body,'base_revision_id':section['current_revision_id']},request,plan)

@router.post(PREFIX+'/{revision}/visuals/{visual_id}/check')
def check_visual(pid,revision,visual_id,body:dict):
    from .paper_plan_visuals import check
    return check(pid,revision,visual_id,body)

@router.post(PREFIX+'/tasks/{task_id}/resume')
def resume_planning_task(pid,task_id,body:dict):
    from .paper_plan_recovery import resume
    return resume(pid,task_id,body)


@router.post(PREFIX+'/{revision}/preparations/{preparation_id}/complete')
def complete_preparation(pid,revision,preparation_id,body:dict):
    from .paper_plan_preparation_receipts import complete
    return complete(pid,revision,preparation_id,body)
