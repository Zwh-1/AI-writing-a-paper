"""Local, API and subscription-demo profiles with explicit commercial terms."""
from copy import deepcopy
from .. import db, security, credential_service
from .contracts import canonical, digest, fail, validate_arguments
from .adapters import CONTRACTS

PAID_DEMOS = {'M30': 'commercial-image-generation', 'M40': 'commercial-plagiarism-review'}
PUBLIC = {'M03', 'M06', 'M09', 'M10', 'M11', 'M12', 'M41', 'M44'}
ACCOUNT = {'M02', 'M13', 'M45', 'M46', 'M47', 'M48'}
OPTIONAL = {'M04', 'M05', 'M34', 'M37', 'M42', 'M43', 'M53'}


def defaults(identity):
    return {'mode': 'demo' if identity in PAID_DEMOS else 'free', 'config': {}, 'revision': 0}


def profile(pid, identity):
    if identity not in CONTRACTS: fail('UNKNOWN_BUSINESS', '未知业务编号')
    security.require_project(pid)
    row = db.one('SELECT * FROM mcp_provider_profiles WHERE project_id=? AND business_id=?', (pid, identity))
    return {**defaults(identity), **({'id': row['id'], 'mode': row['mode'], 'config': db.loads(row['config_json'], {}), 'revision': row['revision']} if row else {})}


def configure(pid, identity, body):
    old = profile(pid, identity)
    if set(body) - {'mode', 'config', 'expected_revision'} or body.get('expected_revision') != old['revision']:
        fail('REVISION_CONFLICT', '提供方配置版本已变化', 409)
    mode = body.get('mode', old['mode']); config = body.get('config', old['config'])
    if mode not in ('free', 'api', 'demo') or identity in PAID_DEMOS and mode == 'free':
        fail('PAID_PROVIDER_DISABLED', '此能力请选择已登记条件的API或Demo', 403)
    if not isinstance(config, dict) or len(canonical(config).encode()) > 32000: fail('INVALID_PROVIDER_CONFIG', '提供方配置须为有界JSON对象')
    if mode != 'demo' and (config.get('access_model') == 'subscription' or config.get('subscription_required') is True):
        fail('SUBSCRIPTION_DEMO_ONLY', '需要订阅或会员的服务只能使用Demo', 403)
    def inspect(value):
        if isinstance(value, dict):
            for k, v in value.items():
                if k.lower() in ('password', 'secret', 'token', 'api_key', 'authorization') or k.lower().endswith(('_token', '_secret', '_password', '_api_key')): fail('SECRET_IN_CONFIG', '凭据须通过专用凭据接口保存', 422)
                inspect(v)
        elif isinstance(value, list):
            for v in value: inspect(v)
    inspect(config)
    if mode != 'api' and config.get('price_per_call', '0') not in ('0', 0): fail('PAID_PROVIDER_DISABLED', '非零价格须选择API模式并登记价格依据', 403)
    if mode == 'api':
        from .api_providers import validate_config
        validate_config(config)
    from .policy import check_url
    if config.get('url'):
        check_url(config['url'], {'allowed_origins': config.get('allowed_origins', []), 'allow_private': config.get('allow_private', False)})
    with db.transaction():
        latest = profile(pid, identity)
        if latest['revision'] != old['revision']: fail('REVISION_CONFLICT', '提供方配置已由其他操作更新', 409)
        stamp = db.now()
        db.execute('INSERT INTO mcp_provider_profiles VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(project_id,business_id) DO UPDATE SET mode=excluded.mode,config_json=excluded.config_json,revision=mcp_provider_profiles.revision+1,updated_at=excluded.updated_at',
                   (old.get('id', db.uid()), pid, identity, mode, canonical(config), 1, stamp, stamp))
        db.audit(pid, 'mcp_free_provider_configured', {'business_id': identity, 'mode': mode})
        from . import registry
        for server in registry.servers(pid):
            if server['config']['builtin'] and server['config'].get('free_suite'):
                registry.save_server(pid, {'expected_revision': server['revision'], 'account_fingerprint': digest([server['config']['account_fingerprint'], identity, old['revision'] + 1, config, mode])}, server['id'])
    return profile(pid, identity)


def catalog(pid):
    from .business_catalog import BUSINESS
    from .provider_manifest import manifest
    result = []
    for i in CONTRACTS:
        saved = profile(pid, i); is_api = saved['mode'] == 'api'
        result.append({**BUSINESS[i], **manifest(i), **saved, 'id': i, 'profile_id': saved.get('id'),
             'price_per_call': str(saved['config'].get('price_per_call', '0')) if is_api else '0',
             'currency': saved['config'].get('currency', 'CNY') if is_api else 'CNY',
             'supported_modes': ['api', 'demo'] if i in PAID_DEMOS else ['free', 'api', 'demo'], 'subscription_policy': 'demo_only',
             'implementation': 'managed_json_api' if is_api else 'paid_demo' if saved['mode'] == 'demo' else 'free_account_adapter' if i in ACCOUNT else 'free_public_or_local' if i in PUBLIC else 'free_optional_runtime' if i in OPTIONAL else 'free_local',
             'provenance_required': True, 'live_paid_enabled': is_api, 'paid_live_enabled': is_api,
             'configured_source': saved['config'].get('url') if is_api else None,
             **({'behavior': '按登记的API请求和响应映射执行，结果保留候选状态；未核对账单时实际金额为未知',
                 'requires': 'API地址、无订阅条款、凭据、报价依据及项目/单项预算'} if is_api else {})})
    return result


def sample(schema, field=''):
    if 'const' in schema: return schema['const']
    if 'enum' in schema: return schema['enum'][0]
    typ = schema.get('type', 'object'); typ = typ[0] if isinstance(typ, list) else typ
    if typ == 'array': return []
    if typ == 'string': return 'DEMO-' + (field or 'example')
    if typ in ('integer', 'number'): return schema.get('minimum', 0)
    if typ == 'boolean': return False
    if typ == 'null': return None
    return {k: sample(v, k) for k, v in schema.get('properties', {}).items() if k in schema.get('required', [])}


def demo(identity, arguments):
    data = sample(CONTRACTS[identity]['output_schema'])
    data.update(demo=True, classification='demonstration_only', not_research_evidence=True,
                demo_notice='商业能力接口演示；没有调用提供方、生成真实报告或产生费用。',
                interface={'business_id': identity, 'input_hash': digest(arguments), 'commercial_provider': PAID_DEMOS.get(identity), 'paid_calls': 0})
    validate_arguments(CONTRACTS[identity]['output_schema'], data)
    return data


def execute(pid, identity, arguments, expected_profile=None):
    validate_arguments(CONTRACTS[identity]['input_schema'], arguments)
    from .domains import collect_refs
    collect_refs(pid, arguments)
    saved = profile(pid, identity)
    if expected_profile is not None and saved != expected_profile: fail('PROVIDER_CONFIG_CHANGED', '提供方配置已变化，请重新发现并重启连接', 409)
    if saved['mode'] == 'demo': return demo(identity, arguments)
    if saved['mode'] == 'api': fail('API_HOST_REQUIRED', 'API须经宿主预算和调用记录入口执行；外部客户端可提交本地免费任务', 403)
    from .free_providers import execute as free_execute
    data = free_execute(pid, identity, deepcopy(arguments), saved['config'])
    validate_arguments(CONTRACTS[identity]['output_schema'], data)
    collect_refs(pid, data)
    data['provider_receipt'] = {'provider': 'yantai-free:' + identity, 'profile_revision': saved['revision'],
        'input_hash': digest(arguments), 'retrieved_at': db.now(), 'price': '0', 'currency': 'CNY', 'demo': False}
    return data


def register(server, pid, readonly, existing):
    """Construct actual callable signatures from the reviewed business schemas."""
    import inspect
    from typing import Any
    from mcp.types import ToolAnnotations
    from .business_catalog import BUSINESS
    operations = dict(existing)
    for identity, contract in CONTRACTS.items():
        if identity in operations: continue
        name = 'free_' + identity.lower()
        def factory(business_id, tool_name, spec):
            frozen_profile = profile(pid, business_id)
            def run(**kwargs) -> dict[str, object]:
                return execute(pid, business_id, {k: v for k, v in kwargs.items() if v is not None}, frozen_profile)
            run.__name__ = tool_name
            required = spec['input_schema']['required']
            run.__signature__ = inspect.Signature([inspect.Parameter(k, inspect.Parameter.KEYWORD_ONLY, annotation=Any,
                default=inspect.Parameter.empty if k in required else None) for k in spec['input_schema']['properties']], return_annotation=dict[str, object])
            return run
        annotation = ToolAnnotations(read_only_hint=identity not in ('M45', 'M46', 'M47', 'M48'), destructive_hint=False, idempotent_hint=identity not in ('M45', 'M46', 'M47', 'M48'), open_world_hint=identity in PUBLIC | ACCOUNT)
        saved = profile(pid, identity)
        description = '；API由宿主按冻结配置与预算执行' if saved['mode'] == 'api' else '；订阅或未配置能力Demo，零外部调用' if saved['mode'] == 'demo' else '；免费后端适配，按实际数据和配置执行'
        server.add_tool(factory(identity, name, contract), name=name, description=identity + '：' + BUSINESS[identity]['title'] + description, annotations=annotation)
        # SDK owns wire validation and execution. Retain our complete JSON Schema.
        tool = server._tool_manager.get_tool(name)
        tool.parameters = deepcopy(contract['input_schema'])
        operations[identity] = name
    return operations
