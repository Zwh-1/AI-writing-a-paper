"""Authenticated local controls and observations; no billable API actions."""
from fastapi import APIRouter, HTTPException
from .. import db, security
from . import policy, telemetry, inventory

router = APIRouter(prefix='/ai-runtime')


@router.post('/projects/{pid}/quality-experiments')
def register_quality_experiment(pid:str,body:dict):
    from ..quality_experiments import register
    return register(pid,body)


@router.post('/projects/{pid}/quality-experiments/{identity}/execute')
@router.post('/projects/{pid}/quality-experiments/{identity}/run')
def execute_quality_experiment(pid:str,identity:str):
    from ..quality_experiments import execute
    return execute(pid,identity)


@router.get('/projects/{pid}/quality-experiments/{identity}')
def quality_report(pid:str,identity:str,blind:bool=True):
    from ..quality_experiments import report
    return report(pid,identity,blind)


@router.post('/projects/{pid}/quality-experiments/{identity}/assessments')
def quality_assessment(pid:str,identity:str,body:dict):
    from ..quality_experiments import assess
    return assess(pid,identity,body)


@router.post('/projects/{pid}/quality-assessments')
def quality_assessment_by_item(pid:str,body:dict):
    security.require_project(pid)
    item=db.one('SELECT experiment_id FROM quality_experiment_items WHERE id=? AND project_id=?',(body.get('item_id'),pid))
    if not item:raise HTTPException(404,'实验样本不属于项目')
    return quality_assessment(pid,item['experiment_id'],body)


@router.get('/projects/{pid}/provider-capabilities')
def provider_capabilities(pid:str):
    security.require_project(pid)
    from .. import provider,model_routing,deepseek_pool
    from ..provider_capabilities import get
    values=[get(provider.config(),provider.get_key()),get(model_routing.config(),security.get_key(model_routing.PROFILE))]
    values.extend(get(deepseek_pool._endpoint_to_provider(e),deepseek_pool.endpoint_key(e)) for e in deepseek_pool.config()['endpoints'])
    return {'items':list({v['fingerprint']:v for v in values}.values()),'probe_performed':False}


@router.get('/projects/{pid}/tasks/{tid}/execution')
def task_execution(pid:str,tid:str):
    security.require_project(pid)
    task=db.one('SELECT * FROM tasks WHERE id=? AND project_id=?',(tid,pid))
    if not task:raise HTTPException(404,'任务不属于项目')
    execution=db.one('SELECT * FROM ai_task_execution WHERE task_id=? AND project_id=?',(tid,pid))
    from ..task_agents import view as agent_view
    return {'task':{k:task[k] for k in ('id','kind','status','attempt','created_at','updated_at')},'legacy':execution is None,'execution':execution,'subagents':agent_view(task),
        'policy':db.loads(execution['policy_blob'],{}) if execution else None,
        'work_cursor':db.loads(execution['work_cursor_blob'],{}) if execution else None,'metrics':telemetry.summary(pid,tid),'attempt_timing':telemetry.attempts(pid,tid)}


@router.get('/projects/{pid}/tasks/{tid}/trace')
def get_trace(pid:str,tid:str,cursor:str|None=None,limit:int=100):
    from .trace import view
    return view(pid,tid,cursor,limit)


@router.get('/projects/{pid}/tasks/{tid}/receipts/{identity}')
def get_receipt(pid:str,tid:str,identity:str):
    from .trace import receipt
    return receipt(pid,tid,identity)


@router.get('/optimization')
def optimization_settings():
    from ..optimization import snapshot
    return {'enabled':db.setting('optimization_enabled',False),'policy':snapshot(),'quality_verified':False,
        'execution_policy':db.setting('task_execution_policy',{})}


@router.put('/optimization')
def put_optimization(body:dict):
    if set(body)-{'enabled','execution_policy'}:raise HTTPException(422,'优化设置包含未知字段')
    if 'enabled' in body:
        if type(body['enabled']) is not bool:raise HTTPException(422,'启用值须为布尔值')
    if 'execution_policy' in body:
        value=body['execution_policy']
        ranges={'work_unit_seconds':(1,300),'transport_idle_seconds':(15,3600),'background_max_wait_seconds':(1,3600),'total_timeout_seconds':(30,604800),'queue_timeout_seconds':(1,604800),'first_content_seconds':(1,3600)}
        if not isinstance(value,dict) or set(value)-set(ranges):raise HTTPException(422,'任务时限设置字段无效')
        for key,n in value.items():
            if key=='total_timeout_seconds' and n is None:continue
            if type(n) is not int or not ranges[key][0]<=n<=ranges[key][1]:raise HTTPException(422,'任务时限超出范围')
    with db.transaction():
        if 'enabled' in body:db.set_setting('optimization_enabled',body['enabled'])
        if 'execution_policy' in body:db.set_setting('task_execution_policy',body['execution_policy'])
    return optimization_settings()


@router.post('/model-assets/verify')
def verify_model_asset(body:dict):
    from ..model_install import status,SPECS
    if body.get('model') not in SPECS:raise HTTPException(422,'模型未登记')
    return status(body['model'],force=True)


@router.post('/tokenizers/register')
def register_tokenizer(body:dict):
    from ..provider_capabilities import identity
    from ..ai_contracts import digest
    from ..model_install import status
    from pathlib import Path
    if set(body)!={'provider','asset_model','file','evidence'} or not isinstance(body['evidence'],str) or not body['evidence'].strip():raise HTTPException(422,'须登记模型映射依据、已安装资产和tokenizer文件')
    asset=status(body['asset_model'],force=True)
    if not asset['ready']:raise HTTPException(409,'tokenizer资产尚未通过磁盘校验')
    path=Path(asset['path'])/body['file']
    if not path.resolve().is_relative_to(Path(asset['path']).resolve()) or body['file'] not in asset['manifest']['files']:raise HTTPException(422,'tokenizer不在已验证清单内')
    from tokenizers import Tokenizer
    Tokenizer.from_file(str(path))
    cfg=body['provider']
    if set(cfg)-{'base_url','model','protocol'}:raise HTTPException(422,'提供商身份字段无效')
    from .. import provider
    key=provider.get_key();registered=db.setting('tokenizer_registry',{})
    registered[digest(identity(cfg,key))]={'asset_model':body['asset_model'],'asset_fingerprint':asset['fingerprint'],'file':body['file'],'evidence':body['evidence'],'disabled':False}
    db.set_setting('tokenizer_registry',registered)
    return {'registered':True,'fingerprint':asset['fingerprint'],'exact':False}


@router.post('/projects/{pid}/compare')
def compare(pid: str, body: dict):
    from .evaluation import compare as compare_tasks
    return compare_tasks(pid,body)


@router.post('/projects/{pid}/context-experiments')
def create_context_experiment(pid:str,body:dict):
    from .context_experiments import create
    return create(pid,body)


@router.get('/projects/{pid}/context-experiments/{identity}')
def get_context_experiment(pid:str,identity:str):
    from .context_experiments import get
    return get(pid,identity)


@router.post('/projects/{pid}/context-assessments')
def record_context_assessment(pid:str,body:dict):
    from .context_experiments import assess
    return assess(pid,body)


@router.get('/policy')
def get_policy():
    return policy.settings()


@router.put('/policy')
def put_policy(body: dict):
    return policy.save(body)


@router.get('/inventory')
def get_inventory():
    return inventory.scan()


@router.get('/projects/{pid}')
def overview(pid: str, task_id: str | None = None):
    security.require_project(pid)
    if task_id and not db.one('SELECT id FROM tasks WHERE project_id=? AND id=?', (pid, task_id)):
        raise HTTPException(404, '任务不属于当前项目')
    from ..budget_usage import charge
    from .health import status as health_status
    health = health_status()
    query = 'SELECT COUNT(*) count FROM ai_node_receipts WHERE project_id=?'
    args = [pid]
    if task_id:
        query += ' AND task_id=?'; args.append(task_id)
    return {'policy_for_new_tasks': policy.settings(), 'metrics': telemetry.summary(pid, task_id),
            'completed_nodes': db.one(query, args)['count'], 'budget_occupancy': charge(pid, task_id=task_id),
            'budget_scope': 'task' if task_id else 'project',
            'capabilities': health['capabilities'], 'health': health,
            'note': '费用与未知预留仍以现有账本为准；图节点完成不代表论文通过人工审查。'}
