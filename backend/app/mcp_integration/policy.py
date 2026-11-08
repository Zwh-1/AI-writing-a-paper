"""Host-side target, source and stage checks; metadata never grants permissions."""
import hashlib
import ipaddress
import socket
from pathlib import Path
from urllib.parse import urlsplit
from .. import db, security
from .contracts import fail, money


def origin(url):
    parsed = urlsplit(url)
    return f'{parsed.scheme}://{parsed.netloc}'.lower()


def check_url(url, config):
    parsed = urlsplit(url)
    if parsed.username or parsed.password or parsed.fragment or parsed.scheme not in ('http', 'https') or not parsed.hostname:
        fail('TARGET_DENIED', 'MCP地址必须为无内嵌凭据的HTTP(S)地址', 403)
    if any(ord(c) < 32 for c in url) or origin(url) not in config['allowed_origins']:
        fail('TARGET_DENIED', '目标不在已批准的精确来源范围内', 403)
    try:
        addresses = {ipaddress.ip_address(row[4][0]) for row in socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == 'https' else 80), type=socket.SOCK_STREAM)}
    except (OSError, ValueError):
        fail('TARGET_UNRESOLVED', '无法解析MCP服务地址', 409)
    if not addresses: fail('TARGET_UNRESOLVED', 'MCP地址无可用IP', 409)
    for address in addresses:
        if address.is_unspecified or address.is_multicast or address.is_link_local:
            fail('TARGET_DENIED', '不允许访问此地址范围', 403)
        if not address.is_global and not config['allow_private']:
            fail('TARGET_DENIED', '内网或本机服务须在连接配置中明确允许', 403)
        if parsed.scheme != 'https' and not address.is_loopback:
            fail('TARGET_DENIED', 'HTTP只允许明确配置的本机回环服务', 403)
    return addresses


def check_executable(config):
    path = Path(config['command'])
    if not path.is_absolute() or not path.is_file() or path.suffix.lower() in ('.cmd', '.bat', '.ps1', '.sh'):
        fail('COMMAND_DENIED', 'stdio须指定已批准的绝对可执行文件；不接受脚本或Shell命令串', 403)
    if path.name.lower() in ('powershell.exe', 'cmd.exe', 'sh.exe', 'bash.exe'):
        fail('COMMAND_DENIED', '不能使用此Shell启动MCP服务', 403)
    if config.get('executable_sha256') != hashlib.sha256(path.read_bytes()).hexdigest():
        fail('EXECUTABLE_CHANGED', '可执行文件哈希已变化，请重新保存审核后的配置', 409)
    if path.name.lower() == 'pwsh.exe':
        # Every PowerShell child session starts with the mandatory version check.
        fail('COMMAND_DENIED', 'MCP进程请直接指定服务可执行文件；不通过PowerShell脚本启动', 403)
    if config.get('cwd') and not Path(config['cwd']).is_dir():
        fail('COMMAND_DENIED', 'MCP工作目录不存在', 403)


def validate_config(config):
    if config.get('free_suite') and not config['builtin']: fail('INVALID_CONFIG', '免费能力集仅用于项目自托管服务')
    if config['builtin']:
        if config['transport'] != 'stdio' or config['command'] or config['args'] or config['endpoint'] or config['auth_mode'] != 'none':
            fail('INVALID_CONFIG', '内置服务由宿主生成启动参数，不接受额外命令、地址或凭据')
        return
    if config['transport'] == 'stdio':
        if config['endpoint'] or config['auth_mode'] != 'none': fail('INVALID_CONFIG', 'stdio配置不能填写HTTP认证或地址')
        check_executable(config)
    else:
        if config['command'] or config['args']: fail('INVALID_CONFIG', 'HTTP配置不能填写本地命令')
        if not config['allowed_origins']: fail('INVALID_CONFIG', '请明确批准服务来源')
        check_url(config['endpoint'], config)


def source_check(pid, refs, *, remote):
    if refs:
        from ..resource_refs import validate
        validate(pid, refs, remote=remote)


def priced_binding(binding, request):
    from copy import deepcopy
    result = deepcopy(binding)
    operation = request['operation']['kind'] + ':' + request['operation']['name']
    if result['policy'].get('operation_prices'): result['price_operation'] = operation
    quote = result['policy'].get('operation_prices', {}).get(operation)
    if quote:
        result['policy'].update(quote)
    return result


def preflight(pid, binding, config, entry, request):
    if binding['policy'].get('access_model') == 'subscription':
        fail('SUBSCRIPTION_DEMO_ONLY', '订阅或会员服务只能使用Demo', 403)
    if db.setting('mcp_free_only:' + pid, True) and money(binding['policy']['price_per_call']) != 0:
        fail('FREE_ONLY', '请先在项目API费用策略中允许按调用量计费，再登记预算和价格依据', 403)
    if not binding['enabled']: fail('MCP_DISABLED', 'MCP绑定已停用', 403)
    if request['purpose'] not in binding['policy']['allowed_stages']:
        fail('STAGE_DENIED', '当前阶段未获准使用此服务', 403)
    token = entry['kind'] + ':' + entry['name']
    if token not in binding['policy']['allowed_operations']:
        fail('TOOL_DENIED', '操作不在当前绑定允许目录中', 403)
    if request.get('business_id') and request['business_id'] not in binding['policy']['business_ids']:
        fail('BUSINESS_DENIED', '此绑定未登记该业务适配', 403)
    source_check(pid, request.get('source_refs', []), remote=not config['builtin'])
    from .api_providers import managed_profile
    routed = managed_profile(pid, binding, config, request)
    if routed and routed[1]['mode'] == 'api':
        from .api_providers import validate_config
        from .contracts import validate_arguments
        from .adapters import CONTRACTS
        from .domains import collect_refs
        identity, saved = routed
        validate_config(saved['config'])
        validate_arguments(CONTRACTS[identity]['input_schema'], request['arguments'])
        source_check(pid, collect_refs(pid, request['arguments']), remote=True)
        quote = {k: str(saved['config'][k]) for k in ('price_per_call', 'max_cost', 'currency', 'pricing_ref')}
        if binding['policy'].get('operation_prices', {}).get(request['operation']['kind'] + ':' + request['operation']['name']) != quote:
            fail('API_PRICING_CHANGED', 'API报价与冻结绑定不一致，请重新启用套件', 409)
    if entry['kind'] in ('resource', 'resource_template'):
        uri = request['operation']['name']
        if entry['kind'] == 'resource_template':
            from .resources import expand
            uri = expand(uri, request['arguments'])
        if not any(uri.startswith(scope) for scope in binding['policy']['resource_scopes']):
            fail('RESOURCE_DENIED', '资源URI不在批准范围中', 403)
    writing = token in binding['policy']['write_operations'] or entry.get('host_write', False)
    if writing:
        if binding['policy']['read_only']: fail('WRITE_DENIED', '此绑定仅允许读取', 403)
        from .contracts import digest
        intent = db.one('SELECT * FROM mcp_write_intents WHERE id=? AND project_id=?', (request.get('intent_id'), pid))
        identity = {k: request.get(k) for k in ('binding_id', 'expected_binding_revision', 'catalog_id', 'operation', 'arguments', 'source_refs', 'purpose')}
        if not intent or intent['state'] != 'approved' or intent['expires_at'] < db.now() or intent['request_hash'] != digest(identity):
            fail('WRITE_APPROVAL_REQUIRED', '外部写入需要与具体目标和参数匹配的有效授权', 403)
    if money(binding['policy']['price_per_call']) > 0 and not binding['policy']['pricing_ref']:
        fail('PRICING_REQUIRED', '计费工具须登记价格依据', 409)
    return writing
