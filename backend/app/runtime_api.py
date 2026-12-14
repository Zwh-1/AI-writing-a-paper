"""Authenticated runtime diagnostics and explicit drain controls; no restarts."""
import json
from pathlib import Path
from fastapi import APIRouter, HTTPException
from . import adapter, db, runtime_identity, security
from .config import ROOT, PORT

router = APIRouter()


@router.get('/runtime/status')
def status():
    services=None
    try:
        path=ROOT/'.runtime'/f'startup-services-{PORT}.status.json'
        if path.stat().st_size<=128*1024:
            value=json.loads(path.read_text(encoding='utf-8-sig'))
            if Path(value.get('data_directory','')).resolve()==security.DATA.resolve():services=value
    except (OSError,ValueError,TypeError):pass
    return {**runtime_identity.status(),'startup_services':services}


@router.get('/runtime/drain')
def admission_status():
    return runtime_identity.drain_status()


@router.put('/runtime/drain')
@db.atomic
def drain(body: dict):
    if set(body) != {'enabled'} or type(body['enabled']) is not bool:
        raise HTTPException(422, '仅支持布尔值 enabled')
    before = runtime_identity.is_draining()
    db.set_setting('runtime_drain', body['enabled'])
    db.audit(None, 'runtime_drain_changed', {'before': before, 'enabled': body['enabled']})
    return runtime_identity.drain_status()


@router.get('/projects/{pid}/runtime-metrics')
def metrics(pid: str):
    security.require_project(pid)
    groups = {}
    for row in db.rows('SELECT status,model,protocol,usage,manifest,cost FROM generation_runs WHERE project_id=? ORDER BY created_at', (pid,)):
        meta = db.loads(row['manifest'], {})
        stage = meta.get('writing_stage') or meta.get('stage') or meta.get('purpose') or 'other'
        value = groups.setdefault(stage, {'stage': stage, 'requests': 0,
            'input_tokens': None, 'output_tokens': None, 'cache_hit_tokens': None,
            'cache_miss_tokens': None, 'cache_unknown_runs': 0, 'cache_known_runs': 0,
            'local_response_reuses': 0, 'layouts': {},'known_cost':None,'unpriced_requests':0,'statuses':{}})
        value['requests'] += 1
        value['statuses'][row['status']]=value['statuses'].get(row['status'],0)+1
        if row['cost'] is None:value['unpriced_requests']+=1
        else:value['known_cost']=(value['known_cost'] or 0)+row['cost']
        layout = meta.get('prompt_layout_version', 'legacy')
        value['layouts'][layout] = value['layouts'].get(layout, 0) + 1
        from .provider_identity import effective
        protocol=effective(row)['effective']['protocol']
        usage = adapter.normalize_usage(db.loads(row['usage'], {}), protocol or 'unknown')
        for key in ('input_tokens', 'output_tokens'):
            if type(usage[key]) is int:value[key] = (value[key] or 0) + usage[key]
        if usage['cache_hit_tokens'] is None or usage['cache_miss_tokens'] is None:
            value['cache_unknown_runs'] += 1
        else:
            value['cache_known_runs'] += 1
            for key in ('cache_hit_tokens', 'cache_miss_tokens'):
                value[key] = (value[key] or 0) + usage[key]
    for row in db.rows("SELECT detail FROM audit WHERE project_id=? AND action='writing_response_cache_reused'", (pid,)):
        stage = db.loads(row['detail'], {}).get('stage', 'other')
        if stage in groups:groups[stage]['local_response_reuses'] += 1
    for value in groups.values():
        denominator = (value['cache_hit_tokens'] or 0) + (value['cache_miss_tokens'] or 0)
        value['weighted_hit_rate'] = value['cache_hit_tokens'] / denominator if denominator else None
    from .ai_runtime.telemetry import summary as timings
    return {'stages': [groups[name] for name in sorted(groups)],'timings':timings(pid),
            'scope': '累计已保存记录；未知用量不补零。本地响应复用避免HTTP，不计为服务商输入缓存命中。'}


@router.get('/runtime/cooperation')
def cooperation_settings():
    from .ai_runtime.cooperation_policy import settings
    return settings()


@router.put('/runtime/cooperation')
@db.atomic
def save_cooperation_settings(body:dict):
    from .ai_runtime.cooperation_policy import settings
    return settings(body)


@router.get('/projects/{pid}/cooperation-metrics')
def cooperation_metrics(pid:str):
    security.require_project(pid)
    rows=db.rows("SELECT u.kind,u.status,u.contract_json,u.created_at,u.updated_at FROM work_units u JOIN task_specs s ON s.id=u.spec_id WHERE s.project_id=? AND json_extract(u.contract_json,'$.scheduler')='cooperation.v1'",(pid,))
    stages={}
    for row in rows:
        value=stages.setdefault(row['kind'],{'capability':row['kind'],'total':0,'states':{},'durations_ms':[]})
        value['total']+=1;value['states'][row['status']]=value['states'].get(row['status'],0)+1
        duration=db.loads(row['contract_json'],{}).get('duration_ms')
        if isinstance(duration,(int,float)):value['durations_ms'].append(duration)
    for value in stages.values():
        durations=sorted(value.pop('durations_ms'));value['p50_ms']=durations[len(durations)//2] if durations else None
        value['p95_ms']=durations[min(len(durations)-1,int(.95*len(durations)))] if durations else None
    leases=db.rows("SELECT state,COUNT(DISTINCT lease_id) AS count FROM runtime_resource_leases WHERE task_id IN (SELECT id FROM tasks WHERE project_id=?) AND state!='released' GROUP BY state",(pid,))
    return {'stages':list(stages.values()),'leases':leases,'scope':'持久化工作单元与容量租约；阶段可重叠，不能相加为业务总耗时。'}


@router.get('/projects/{pid}/cooperation-implementations')
def cooperation_implementations(pid:str):
    from .ai_runtime.implementations import catalog
    return catalog(pid)
