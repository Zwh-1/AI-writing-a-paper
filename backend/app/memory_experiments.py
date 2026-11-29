"""Five frozen memory branches share sources, controls and one metered budget."""
from copy import deepcopy
import math
from fastapi import HTTPException
from . import db,security,project_memory,resource_refs
from .memory_store import digest

VARIANTS=('A','B','C','D','E')
LABELS={'A':'无长期记忆','B':'原有作者／工作记忆','C':'来源核验的原子经验','D':'原子经验与已验证整理成果','E':'增加主题关系导航'}


def get(pid,identity):
    security.require_project(pid);value=db.setting('memory_experiment:'+pid+':'+identity)
    if not value:raise HTTPException(404,'记忆实验不属于项目')
    return value


def branches(snapshot):
    from . import memory_learning
    entries=project_memory.snapshot_entries(snapshot)
    resolved=[(ref,db.loads(security.read_blob(ref['blob']).decode())) for ref in entries]
    result={}
    for variant in VARIANTS:
        snap=deepcopy(snapshot);snap.pop('catalog_blob',None);snap.pop('entry_count',None)
        selected=[]
        for ref,data in resolved:
            if data.get('memory_kind')=='episode':continue
            if variant=='A':continue
            if data.get('memory_kind')=='procedural_experience':
                if variant=='B':continue
                if variant=='C' and model_derived(None,ref['id'],data):continue
            selected.append(deepcopy(ref))
        snap['entries']=selected
        if variant=='A':snap['policy']['enabled']=False
        if variant!='E':snap['learning_topics']=[]
        result[variant]=snap
    return result


@db.atomic
def create(pid,body):
    if set(body)-{'section_id','instruction','operation','budget_limit'}:raise HTTPException(422,'实验字段无效')
    from . import tasks,writing_live
    from .ai_runtime.policy import new_protocol,memory_experiment_branch
    from .writing_continuity import collect
    from .budget_usage import charge
    project=security.require_project(pid);section=security.require_section(body.get('section_id'))
    if section['project_id']!=pid:raise HTTPException(404,'章节不属于项目')
    budget=body.get('budget_limit')
    if type(budget) not in (int,float) or not math.isfinite(budget) or budget<=0 or charge(pid)+budget>project['budget']:
        raise HTTPException(422,'请指定不超过项目剩余额度的实验总费用上限')
    if db.one("SELECT id FROM tasks WHERE project_id=? AND status IN ('queued','running') LIMIT 1",(pid,)):
        raise HTTPException(409,'请在项目任务结束后冻结实验输入')
    instruction=body.get('instruction','')
    if not isinstance(instruction,str) or len(instruction)>12000:raise HTTPException(422,'实验指令无效')
    operation=body.get('operation','generate')
    if operation not in ('generate','revise'):raise HTTPException(422,'实验操作无效')
    base={'section_id':section['id'],'base_revision_id':section['current_revision_id'],'operation':operation,'instruction':instruction}
    tasks.writing_preflight(pid,base)
    _,guard,_=collect(pid,section['id'],mode='full_manuscript')
    guard.update(section_id=section['id'],rule_package_id=project['rule_package_id'],live_input_versions=writing_live.versions(pid))
    protocol=new_protocol(pid);snapshots=branches(protocol['memory']);identity=db.uid();jobs=[]
    route=configuration_identity()
    # Every branch is frozen BEFORE any task can produce episodes or feedback.
    for variant in VARIANTS:
        frozen=deepcopy(protocol);frozen['memory']=snapshots[variant]
        with memory_experiment_branch(snapshots[variant]):
            task=tasks.enqueue(pid,'write',{**base,'ai_runtime':frozen,'memory_experiment_id':identity,
                'memory_experiment_variant':variant,'budget_limit':float(budget)})
        jobs.append({'variant':variant,'task_id':task['id'],'memory_hash':digest(snapshots[variant]),
                     'entry_count':len(snapshots[variant]['entries'])})
    background_runs=set();seen=set();pending=[row['id'] for row in project_memory.snapshot_entries(protocol['memory'])]
    while pending and len(seen)<500:
        record_id=pending.pop()
        if record_id in seen:continue
        seen.add(record_id)
        raw=db.one("SELECT data FROM studio_records WHERE project_id=? AND id=? AND deleted_at IS NULL",(pid,record_id))
        if not raw:continue
        data=db.loads(raw['data'],{});origin=data.get('origin') or {}
        if origin.get('run_id'):
            if db.one('SELECT id FROM generation_runs WHERE project_id=? AND id=?',(pid,origin['run_id'])):background_runs.add(origin['run_id'])
        pending.extend(ref['id'] for ref in data.get('source_refs',[]) if ref.get('type')=='note')
    value={'schema':'memory.experiment.v1','id':identity,'project_id':pid,'branches':jobs,
        'task_ids':[row['task_id'] for row in jobs],'input_guard':guard,'budget_limit':float(budget),
        'memory_watermark':protocol['memory'].get('watermark',0),'created_at':db.now(),'route_configuration':route,
        'background_run_ids':sorted(background_runs),'background_lineage_complete':not pending,
        'adoption':'manual_only','labels':LABELS,'quality':'not_assessed','comparability':
        '若某分支没有新增已验证经验，可能与前一分支内容相同；不得伪造差异或收益。'}
    db.set_setting('memory_experiment:'+pid+':'+identity,value)
    return value


def guard(task,reservation=0,exclude_run_ids=()):
    body=db.loads(task.get('payload'),{}) if isinstance(task.get('payload'),str) else task.get('payload',{}) or {}
    if not body.get('memory_experiment_id'):return
    value=get(task['project_id'],body['memory_experiment_id'])
    if task['id'] not in value['task_ids'] or body.get('budget_limit')!=value['budget_limit']:
        raise HTTPException(409,'实验任务或预算绑定已变化')
    if value.get('route_configuration')!=configuration_identity(unscoped=True):
        raise HTTPException(409,{'code':'MEMORY_EXPERIMENT_ROUTE_CHANGED','message':'实际模型、接口、密钥范围或生成配置已变化；已保留完成结果，不能继续作为同配置对照'})
    expected=value['route_configuration']
    from . import provider
    actual=provider.config()
    import hashlib
    scope=provider._REQUEST.get() or {}
    if scope.get('key') and hashlib.sha256(str(scope['key']).encode()).hexdigest()!=expected.get('credential_scope'):
        raise HTTPException(409,{'code':'MEMORY_EXPERIMENT_ROUTE_CHANGED','message':'实际请求的账户范围已变化，不能继续作为相同配置对照'})
    if any(actual.get(name)!=expected.get(name) for name in ('base_url','model','protocol','temperature','top_p','seed','thinking_enabled','reasoning_effort')):
        raise HTTPException(409,{'code':'MEMORY_EXPERIMENT_ROUTE_CHANGED','message':'实际请求发生路由回退或生成设置变化，不能作为可比实验继续发送'})
    from .writing_live import validate
    validate(task['project_id'],value['input_guard'])
    if security.require_project(task['project_id'])['rule_package_id']!=value['input_guard']['rule_package_id']:
        raise HTTPException(409,'实验规则包已变化')
    from .budget_usage import charge_tasks
    from .summary_billing import BudgetExceeded
    if charge_tasks(task['project_id'],value['task_ids'],exclude_run_ids=exclude_run_ids)+reservation>value['budget_limit']:
        raise BudgetExceeded('五组记忆实验已达到共同费用上限，已保留完成结果')


def results(pid,identity):
    value=get(pid,identity);rows=[]
    from .ai_runtime.context_experiments import assessment
    for branch in value['branches']:
        task=db.one('SELECT * FROM tasks WHERE id=? AND project_id=?',(branch['task_id'],pid))
        result=db.loads(task.get('result'),{}) or {};quality=assessment(pid,task['id'],result)
        runs=db.rows('SELECT status,cost,usage,manifest,model,protocol FROM generation_runs WHERE task_id=?',(task['id'],))
        rows.append({**branch,'status':task['status'],'result_hash':digest(result),'assessment':quality,
            'request_count':len(runs),**cost_summary(pid,runs),
            'unknown_cost_count':sum(row['cost'] is None and row['status'] not in ('failed_before_send','rejected') for row in runs)})
    background=[db.one('SELECT id,status,cost,manifest,model,protocol FROM generation_runs WHERE project_id=? AND id=?',(pid,rid)) for rid in value.get('background_run_ids',[])]
    background_costs=cost_summary(pid,[run for run in background if run]);known_background=background_costs['known_cost']
    unknown_background=sum(not run or run['cost'] is None and run['status'] not in ('failed_before_send','rejected') for run in background)
    return {**value,'results':rows,'quality':'human_assessment_required',
        'background_cost_included':True,'background_known_cost':known_background,
        'background_unknown_cost_count':unknown_background,
        'combined_known_cost':sum(row['known_cost'] for row in rows)+known_background if known_background is not None and all(row['known_cost'] is not None for row in rows) else None,
        'background_cost_by_currency':background_costs['known_cost_by_currency'],'budget_currency':background_costs['cost_currency'],
        'background_allocation':'unique historical model consolidation runs in frozen memory lineage; no assumed amortization',
        'performance_claim':'not_established_without_comparable_results'}


def configuration_identity(unscoped=False):
    import hashlib
    from . import provider,model_routing
    if unscoped:
        token=provider._REQUEST.set(None)
        try:return configuration_identity()
        finally:provider._REQUEST.reset(token)
    cfg=provider.config();scope=provider._REQUEST.get() or {}
    key=scope.get('key') or provider.get_key()
    primary={name:cfg.get(name) for name in ('base_url','model','protocol','temperature','top_p','seed','thinking_enabled','reasoning_effort','max_output_tokens','context_limit','json_mode')}
    primary['credential_scope']=hashlib.sha256(str(key or '').encode()).hexdigest()
    backup=model_routing.config()
    primary['fallback_configuration']=digest({name:backup.get(name) for name in ('enabled','base_url','model','protocol','reasoning_effort','temperature','supports_images')})
    return primary


def model_derived(pid,identity,data=None):
    seen=set();pending=[identity]
    while pending and len(seen)<500:
        current=pending.pop()
        if current in seen:continue
        seen.add(current)
        row=db.one("SELECT project_id,data FROM studio_records WHERE id=? AND kind='note'",(current,))
        if not row:continue
        if pid is None:pid=row['project_id']
        if row['project_id']!=pid:continue
        value=db.loads(row['data'],{})
        if value.get('memory_kind')=='procedural_experience' and (value.get('origin') or {}).get('run_id'):return True
        pending.extend(ref['id'] for ref in value.get('source_refs',[]) if ref.get('type')=='note')
    return bool(pending)


def cost_summary(pid,runs):
    from .expense_evidence import budget_currency
    from .provider_identity import effective
    currency=budget_currency(pid);groups={}
    for run in runs:
        if run['cost'] is None or run['status'] in ('failed_before_send','rejected'):continue
        unit=effective(run)['effective'].get('currency') or currency
        groups[unit]=groups.get(unit,0)+run['cost']
    compatible=not groups or set(groups)=={currency}
    return {'known_cost':sum(groups.values()) if compatible else None,'known_cost_by_currency':groups,'cost_currency':currency,'cost_currency_compatible':compatible}
