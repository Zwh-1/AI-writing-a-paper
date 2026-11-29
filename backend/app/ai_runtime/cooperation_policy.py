"""Server-owned cooperative policies; old tasks keep their frozen behavior."""
from copy import deepcopy
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from fastapi import HTTPException
from .. import db

_CACHE=ContextVar('cooperative_frozen_policy',default=None)
VERSION='cooperation.v1'
DEFAULT={'version':VERSION,'enabled':True,'writing':3,'summary':3,'ocr':2,'retrieval':3,'rules':2,'parsing':2,
         'global_workers':8,'project_workers':3,'model_workers':6,'account_workers':3,
         'model_balance':True,'wait_seconds':600,'lease_seconds':120}
LIMITS={'writing':(1,3),'summary':(1,3),'ocr':(1,3),'retrieval':(1,3),'rules':(1,3),'parsing':(1,3),
        'global_workers':(1,32),'project_workers':(1,8),'model_workers':(1,16),
        'account_workers':(1,8),'wait_seconds':(1,3600),'lease_seconds':(30,600)}


def validate(value):
    # v1 snapshots created before writing concurrency keep all original fields.
    if isinstance(value,dict) and 'writing' not in value:value={**value,'writing':DEFAULT['writing']}
    if not isinstance(value,dict) or set(value)-{'endpoints','parser_snapshot','pool_strategy','pool_identity','resource_limits'}!=set(DEFAULT) or value.get('version')!=VERSION:
        raise HTTPException(422,'协同执行策略格式或版本无效')
    for key in ('enabled','model_balance'):
        if type(value[key]) is not bool:raise HTTPException(422,'协同执行开关须为布尔值')
    for key,(low,high) in LIMITS.items():
        if type(value[key]) is not int or not low<=value[key]<=high:
            raise HTTPException(422,f'协同执行参数 {key} 须为 {low} 至 {high} 的整数')
    if 'endpoints' in value and (not isinstance(value['endpoints'],list) or len(value['endpoints'])>32):
        raise HTTPException(422,'协同端点快照无效')
    return deepcopy(value)


def settings(body=None):
    if body is not None:
        if not isinstance(body,dict) or set(body)-set(DEFAULT):raise HTTPException(422,'未知的协同执行配置')
        value=validate({**settings(),**body})
        db.set_setting('cooperation_policy',value)
        db.audit(None,'cooperation_policy_changed',value)
        return value
    return validate({**DEFAULT,**db.setting('cooperation_policy',{})})


def for_task(task):
    cached=_CACHE.get()
    identity=(str(db.DB_PATH),task.get('id'),task.get('attempt',0)) if task else None
    if cached and cached[0]==identity:return deepcopy(cached[1])
    from .policy import frozen
    protocol=frozen(task) if task else {}
    value=protocol.get('cooperation')
    # Missing policy means an old resumable task, never an implicit upgrade.
    return validate(value) if value is not None else {**DEFAULT,'enabled':False}


def limit(task,capability):
    value=for_task(task)
    if not value['enabled']:return 1
    from .policy import frozen
    cached=_CACHE.get();identity=(str(db.DB_PATH),task.get('id'),task.get('attempt',0))
    ceiling=cached[2] if cached and cached[0]==identity else frozen(task)['max_parallel_checks']
    return min(value.get(capability,1),ceiling)


def snapshot(project_id=None):
    from .. import deepseek_pool
    from .admission import account_key,endpoint_key
    value=settings();value['endpoints']=[];value['resource_limits']={}
    pool=deepseek_pool.config();value['pool_strategy']=deepcopy(pool['strategy'])
    value['pool_identity']={key:pool[key] for key in ('unified','active_endpoint_id') if key in pool}
    for endpoint in deepseek_pool.config()['endpoints']:
        item={key:deepcopy(endpoint[key]) for key in deepseek_pool.ENDPOINT_FIELDS if key in endpoint}
        item['credential_fingerprint']=deepseek_pool._hash_key(deepseek_pool.endpoint_key(endpoint))
        value['endpoints'].append(item)
        credential=deepseek_pool.endpoint_key(endpoint)
        for resource,capacity in ((account_key(endpoint,credential),int(endpoint.get('account_concurrency',value['account_workers']))),(endpoint_key(endpoint),int(endpoint.get('max_concurrency',value['account_workers'])))):
            current=value['resource_limits'].setdefault(resource,{'concurrency':capacity,'rpm':0,'tpm':0})
            current['concurrency']=min(current['concurrency'],capacity)
            for rate in ('rpm','tpm'):
                candidate=int(endpoint.get(rate,0))
                if candidate:current[rate]=min(current[rate],candidate) if current[rate] else candidate
    if project_id is not None:
        from .. import parsing_service,research_records
        config=parsing_service.settings(project_id)
        value['parser_snapshot']={'configuration':config,'credentials':{name:deepseek_pool._hash_key(research_records.read_secret('parse:'+project_id+':'+name)) for name in config.get('providers',{})}}
    return value


@contextmanager
def scope(task):
    if task is None:
        yield;return
    identity=(str(db.DB_PATH),task.get('id'),task.get('attempt',0));cached=_CACHE.get()
    if cached and cached[0]==identity:
        yield;return
    from .policy import frozen
    protocol=frozen(task);value=protocol.get('cooperation')
    value=validate(value) if value is not None else {**DEFAULT,'enabled':False}
    token=_CACHE.set((identity,value,protocol['max_parallel_checks']))
    try:yield
    finally:_CACHE.reset(token)


def scoped(operation):
    @wraps(operation)
    def invoke(task,*args,**kwargs):
        with scope(task):return operation(task,*args,**kwargs)
    return invoke
