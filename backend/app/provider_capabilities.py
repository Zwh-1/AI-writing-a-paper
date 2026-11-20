"""Evidence-scoped provider capabilities shared by parameters and response modes."""
import sqlite3
from . import db
from .ai_contracts import digest

CAPABILITIES=('text_generation','json_object','strict_schema','tools','streaming','reasoning_parameter','reasoning_usage','images')


def identity(cfg, key=None):
    import hashlib
    return {**{name:cfg.get(name) for name in ('base_url','model','protocol')},
            'credential_scope':hashlib.sha256(str(key or '').encode()).hexdigest()}


def get(cfg,key=None):
    scope=identity(cfg,key);fingerprint=digest(scope)
    try:saved=db.setting('provider_capability:'+fingerprint,{})
    except sqlite3.OperationalError as error:
        if 'no such table' not in str(error):raise
        saved={}
    caps={name:{'status':'unknown','evidence':None} for name in CAPABILITIES}
    caps.update(saved.get('capabilities',{}))
    return {'identity':scope,'capabilities':caps,'fingerprint':digest([scope,caps]),'recorded_at':saved.get('recorded_at')}


def record(cfg,key,name,status,evidence):
    if name not in CAPABILITIES or status not in ('supported','unsupported','unknown') or not evidence:
        raise ValueError('能力名称、状态或证据无效')
    value=get(cfg,key);value['capabilities'][name]={'status':status,'evidence':evidence}
    value['recorded_at']=db.now()
    db.set_setting('provider_capability:'+digest(value['identity']),value)
    return get(cfg,key)


def record_observed(scope,name,evidence):
    if name not in CAPABILITIES or not evidence or not scope.get('credential_scope'):raise ValueError('实际能力证据无效')
    identity_hash=digest(scope);saved=db.setting('provider_capability:'+identity_hash,{})
    saved.setdefault('capabilities',{})[name]={'status':'supported','evidence':evidence}
    saved['recorded_at']=db.now()
    db.set_setting('provider_capability:'+identity_hash,saved)


def options(cfg,key=None):
    from .provider import ProviderError
    from .ai_contracts.request import GenerationOptionsV1
    requested={k:cfg[k] for k in ('max_output_tokens','timeout_seconds','connect_timeout_seconds',
        'read_timeout_seconds','write_timeout_seconds','pool_timeout_seconds',
        'thinking_enabled','reasoning_effort','json_mode','streaming') if k in cfg}
    effort=cfg.get('reasoning_effort')
    if effort is not None and effort not in ('low','medium','high','max'):
        error=ProviderError('推理参数不在已登记的允许范围');error.code='MODEL_OPTION_UNSUPPORTED';raise error
    cap=get(cfg,key)
    for requested_flag,capability in (('agent_transport','tools'),('streaming','streaming'),('response_schema','strict_schema')):
        if cfg.get(requested_flag) and cap['capabilities'][capability]['status']=='unsupported':
            error=ProviderError('实际端点已确认不支持本次请求能力：'+capability);error.code='MODEL_OPTION_UNSUPPORTED';raise error
    if effort is not None and cap['capabilities']['reasoning_parameter']['status']=='unsupported':
        error=ProviderError('实际模型已确认不支持所选推理参数');error.code='MODEL_OPTION_UNSUPPORTED';raise error
    effective=dict(requested)
    if effective.get('thinking_enabled') is False and effort is not None:
        error=ProviderError('推理强度与关闭思考的配置冲突');error.code='MODEL_OPTION_UNSUPPORTED';raise error
    return GenerationOptionsV1(requested=requested,effective=effective,sources={k:'frozen_configuration' for k in requested}),cap
