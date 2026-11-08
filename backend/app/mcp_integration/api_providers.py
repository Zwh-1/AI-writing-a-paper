"""Managed JSON APIs: explicit commercial terms, bounded mappings and no retries."""
from copy import deepcopy
import base64
import json
from urllib.parse import parse_qsl, urlsplit
from .. import db, resource_refs
from .contracts import canonical, digest, fail, money, validate_arguments


def validate_config(config):
    from .policy import check_url
    if not isinstance(config.get('url'), str) or not 1 <= len(config['url']) <= 2000:
        fail('API_CONFIG_REQUIRED', 'API地址须为有效HTTP(S)地址')
    origins = config.get('allowed_origins')
    if not isinstance(origins, list) or not 1 <= len(origins) <= 20 or any(not isinstance(value, str) for value in origins):
        fail('API_CONFIG_REQUIRED', '须登记1至20个精确来源地址')
    if type(config.get('allow_private', False)) is not bool or type(config.get('include_sources', False)) is not bool:
        fail('API_CONFIG_REQUIRED', 'allow_private和include_sources须为布尔值')
    terms = config.get('access_model')
    if terms == 'subscription' or config.get('subscription_required') is True:
        fail('SUBSCRIPTION_DEMO_ONLY', '需要订阅或会员的服务只能使用Demo', 403)
    if terms not in ('free_api', 'metered_api') or config.get('subscription_required') is not False:
        fail('API_TERMS_REQUIRED', 'API须明确登记free_api或metered_api，并声明不要求订阅')
    if not isinstance(config.get('terms_ref'), str) or not config['terms_ref'].strip():
        fail('API_TERMS_REQUIRED', '请登记服务商的API使用条件依据')
    for key in ('price_per_call', 'max_cost', 'currency', 'pricing_ref', 'url', 'allowed_origins'):
        if key not in config: fail('API_CONFIG_REQUIRED', 'API缺少配置：' + key)
    amount = money(config['price_per_call']); ceiling = money(config['max_cost'])
    if config['currency'] not in ('CNY', 'USD') or not isinstance(config['pricing_ref'], str) or not config['pricing_ref'].strip():
        fail('API_PRICING_REQUIRED', '请登记币种和价格依据')
    if terms == 'free_api' and amount or terms == 'metered_api' and amount <= 0 or ceiling < amount:
        fail('API_PRICING_REQUIRED', '免费API价格须为0；计量API须登记每次预留上限及累计预算')
    if type(config.get('max_request_bytes', 256000)) is not int or not 1024 <= config.get('max_request_bytes', 256000) <= 5 * 1024 * 1024:
        fail('INVALID_API_LIMIT', 'API请求上限为1024字节至5MiB')
    if config.get('protocol', 'domain_json') != 'domain_json': fail('API_PROTOCOL_UNSUPPORTED', '当前支持有显式输入输出映射的JSON API')
    if any(key.lower() in ('key', 'api_key', 'token', 'access_token', 'secret', 'signature') for key, _ in parse_qsl(urlsplit(config['url']).query)):
        fail('SECRET_IN_CONFIG', 'API认证信息须在凭据框保存')
    check_url(config['url'], {'allowed_origins': config['allowed_origins'], 'allow_private': config.get('allow_private', False)})
    for name in ('request_template', 'response_template'):
        if name in config: render(config[name], {}, {}, validate_only=True)


def pointer(value, path):
    if not isinstance(path, str) or path and not path.startswith('/'):
        fail('API_MAPPING_INVALID', '字段引用须为JSON Pointer')
    try:
        for key in path.split('/')[1:] if path else []:
            key = key.replace('~1', '/').replace('~0', '~')
            if isinstance(value, list):
                if not key.isdecimal(): raise KeyError()
                value = value[int(key)]
            else: value = value[key]
        return deepcopy(value)
    except (KeyError, IndexError, TypeError): fail('API_MAPPING_MISSING', 'API映射字段不存在')


def render(template, arguments, response, *, validate_only=False):
    count = 0
    def walk(value, depth=0):
        nonlocal count
        count += 1
        if count > 3000 or depth > 32: fail('API_MAPPING_LIMIT', 'API映射结构过深或过大')
        if isinstance(value, dict):
            for transform in ('$json', '$parse_json'):
                if transform in value:
                    if set(value) != {transform}: fail('API_MAPPING_INVALID', '转换指令不能混合其他字段')
                    converted = walk(value[transform], depth + 1)
                    if validate_only: return None
                    if transform == '$json': return canonical(converted)
                    try:
                        if not isinstance(converted, str): raise ValueError()
                        return json.loads(converted)
                    except (ValueError, TypeError): fail('API_MAPPING_INVALID', 'API字段不是可解析的JSON文本')
            for marker, source in (('$arguments', arguments), ('$response', response)):
                if marker in value:
                    if set(value) != {marker}: fail('API_MAPPING_INVALID', '字段引用不能混合其他字段')
                    if validate_only:
                        if not isinstance(value[marker], str) or value[marker] and not value[marker].startswith('/'): fail('API_MAPPING_INVALID', '字段引用须为JSON Pointer')
                        return None
                    return pointer(source, value[marker])
            return {key: walk(item, depth + 1) for key, item in value.items()}
        if isinstance(value, list): return [walk(item, depth + 1) for item in value]
        return value
    return walk(template)


def selected_sources(pid, arguments):
    from .domains import collect_refs
    from .free_sources import original, attachment
    values = []
    for ref in collect_refs(pid, arguments):
        resource_refs.validate(pid, [ref], remote=True)
        if ref['type'] in ('file', 'asset'):
            row, raw = original(pid, ref)
            values.append({'ref': ref, **attachment(row['name'], raw)})
        elif ref['type'] == 'source':
            from ..knowledge_service import read_source
            values.append({'ref': ref, 'content': read_source(pid, ref['id'], remote=True)})
        elif ref['type'] == 'reference':
            from ..reference_service import get
            values.append({'ref': ref, 'metadata': get(pid, ref['id'])['metadata']})
        else: fail('API_SOURCE_UNSUPPORTED', '该引用不支持自动展开，请使用已批准的原件或原文段落')
    return values


def execute(pid, identity, arguments, saved, before_send, cancelled, request_key):
    from .adapters import CONTRACTS
    from .free_sources import fetch
    config = saved['config']
    validate_config(config)
    context = {'business_id': identity, 'arguments': arguments, 'output_schema': CONTRACTS[identity]['output_schema']}
    if config.get('include_sources'):
        context['sources'] = selected_sources(pid, arguments)
    # Templates can select the complete envelope through the $arguments pointer.
    payload = render(config['request_template'], context, {}) if 'request_template' in config else context
    body = canonical(payload).encode('utf-8')
    if len(body) > config.get('max_request_bytes', 256000): fail('API_REQUEST_TOO_LARGE', 'API请求超出配置上限，请缩小来源范围')
    if cancelled(): raise InterruptedError('API发送前取消')
    before_send()
    raw, headers = fetch(config['url'], config, method='POST', content=body,
                         headers={'Content-Type': 'application/json', 'Idempotency-Key': request_key}, secret_key=f'mcp-provider:{pid}:{identity}')
    # The host archives the exact upstream body even when mapping/schema fails.
    evidence = {'body_base64': base64.b64encode(raw).decode('ascii'), 'request_id': headers.get('x-request-id')}
    from fastapi import HTTPException
    try:
        try: response = json.loads(raw)
        except (ValueError, UnicodeDecodeError): fail('API_RESULT_INVALID', 'API未返回有效JSON对象', 409)
        response_hash = digest(response)
        result = render(config['response_template'], context, response) if 'response_template' in config else response
        if not isinstance(result, dict): fail('API_RESULT_INVALID', 'API映射结果须为业务JSON对象', 409)
        validate_arguments(CONTRACTS[identity]['output_schema'], result)
        if result.get('demo') or result.get('not_research_evidence'):
            fail('API_DEMO_RESULT', 'API返回演示标记，不能登记为真实调用结果', 409)
        from .domains import collect_refs
        collect_refs(pid, result)
    except HTTPException as error:
        return {'isError': True, 'content': [{'type': 'text', 'text': canonical(error.detail)}], '_api_response': evidence}
    # Server receipts never settle money: only independent billing evidence can.
    result['provider_receipt'] = {'provider': 'yantai-api:' + identity, 'profile_revision': saved['revision'],
        'input_hash': digest(arguments), 'response_hash': response_hash, 'retrieved_at': db.now(), 'demo': False,
        'access_model': config['access_model'], 'terms_ref': config['terms_ref'], 'origin': config['allowed_origins'],
        'reserved_ceiling': str(money(config['price_per_call'])), 'currency': config['currency'],
        'pricing_ref': config['pricing_ref'], 'actual_cost': None, 'billing_status': 'unknown' if money(config['price_per_call']) else 'configured_free',
        'request_id': headers.get('x-request-id'), 'candidate_only': True}
    return {'structuredContent': result, 'content': [], '_api_response': evidence}


def managed_profile(pid, binding, config, request):
    """Only the host executor can run API profiles, including original eight tools."""
    if not config.get('builtin') or not config.get('free_suite') or request['operation']['kind'] != 'tool': return None
    from .providers import profile
    identity = next((key for key, operation in binding['policy']['business_operations'].items() if operation == request['operation']['name']), None)
    if not identity: return None
    saved = profile(pid, identity)
    return (identity, saved) if saved['mode'] in ('api', 'demo') else None
