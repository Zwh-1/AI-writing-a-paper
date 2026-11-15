"""Official SDK boundary; automatic negotiation only, no business-call retries."""
import asyncio
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
import anyio
from .. import db, credential_service
from .contracts import fail, digest, validate_schema
from .policy import check_url, check_executable
from .io import run as run_io


def wire(value):
    return value.model_dump(mode='json', by_alias=True, exclude_none=True)


@asynccontextmanager
async def open_connection(pid, config, server_id, timeout=30, auth_session=None, elicitation_callback=None):
    from mcp import Client, StdioServerParameters
    from .stdio_transport import bounded_stdio_client as stdio_client
    from mcp.client.streamable_http import streamable_http_client
    if config['transport'] == 'stdio':
        if config['builtin']:
            from ..config import ROOT
            spec = StdioServerParameters(command=sys.executable, args=['-I', '-X', 'utf8', str(ROOT / 'runner.py'), 'mcp-server', pid],
                cwd=str(ROOT), env={'PAPER_DATA_DIR': str(Path(db.DB_PATH).parent), 'PYTHONIOENCODING': 'utf-8'})
            if config.get('free_suite'): spec.args.append('--free-suite')
        else:
            await run_io(check_executable, config)
            spec = StdioServerParameters(command=config['command'], args=config['args'], cwd=config['cwd'] or None, env={'PYTHONIOENCODING': 'utf-8'})
        # Diagnostic stdout must never enter normal logs, and stderr cannot fill disk.
        with open(os.devnull, 'w', encoding='utf-8') as errors:
            async with Client(stdio_client(spec, errlog=errors), mode='legacy' if config['protocol_mode'] == 'legacy' else 'auto', read_timeout_seconds=timeout, cache=None, elicitation_callback=elicitation_callback) as client:
                if config['protocol_mode'] not in ('auto', 'legacy') and client.protocol_version != config['protocol_mode']:
                    fail('PROTOCOL_VERSION_MISMATCH', '服务不支持指定的现代协议版本', 409)
                yield client
    else:
        import httpx2
        class PinnedTransport(httpx2.AsyncBaseTransport):
            def __init__(self): self.inner = httpx2.AsyncHTTPTransport(retries=0)
            async def handle_async_request(self, request):
                original = request.url
                addresses = await run_io(check_url, str(original), config)
                address = sorted(addresses, key=lambda a: (a.version, str(a)))[0]
                pinned = httpx2.Request(request.method, original.copy_with(host=str(address)),
                    headers={**dict(request.headers), 'host': original.netloc.decode('ascii')}, stream=request.stream,
                    extensions={**request.extensions, 'sni_hostname': original.host})
                response = await self.inner.handle_async_request(pinned)
                return response
            async def aclose(self): await self.inner.aclose()
        headers = {}
        auth = None
        if config['auth_mode'] == 'oauth':
            from .auth import provider
            auth = await run_io(provider, pid, config, server_id, auth_session)
        elif config['auth_mode'] == 'bearer':
            token = await run_io(credential_service.read_secret, 'mcp:' + server_id)
            if not token: fail('AUTH_REQUIRED', '请先在设置中授权或保存服务凭据', 409)
            if config.get('account_fingerprint') and __import__('hashlib').sha256(token.encode()).hexdigest() != config['account_fingerprint']:
                fail('ACCOUNT_CHANGED', '凭据身份与冻结配置不匹配，请重新确认服务配置', 409)
            headers['Authorization'] = 'Bearer ' + token
        async with httpx2.AsyncClient(transport=PinnedTransport(), headers=headers, auth=auth, follow_redirects=False, trust_env=False, timeout=timeout) as http:
            async with Client(streamable_http_client(config['endpoint'], http_client=http, max_sse_event_size=8 * 1024 * 1024), mode='legacy' if config['protocol_mode'] == 'legacy' else 'auto', read_timeout_seconds=timeout, cache=None, elicitation_callback=elicitation_callback) as client:
                if config['protocol_mode'] not in ('auto', 'legacy') and client.protocol_version != config['protocol_mode']:
                    fail('PROTOCOL_VERSION_MISMATCH', '服务不支持指定的现代协议版本', 409)
                try: yield client
                finally:
                    if auth:
                        from .auth import save_context
                        with anyio.CancelScope(shield=True):
                            await run_io(save_context, auth, server_id)


@asynccontextmanager
async def connection(pid, config, server_id, timeout=30, auth_session=None, elicitation_callback=None):
    if config['transport'] == 'stdio':
        from .connections import pooled
        @asynccontextmanager
        async def opener():
            holder = {'callback': None}
            async def relay(context, params):
                if holder['callback'] is None:
                    from mcp_types import ElicitResult
                    return ElicitResult(action='decline')
                return await holder['callback'](context, params)
            async with open_connection(pid, config, server_id, 900, elicitation_callback=relay) as session:
                yield session, holder
        async with pooled([str(db.DB_PATH), pid, server_id, config], opener) as (session, holder):
            holder['callback'] = elicitation_callback
            try: yield session
            finally: holder['callback'] = None
    else:
        async with open_connection(pid, config, server_id, timeout, auth_session, elicitation_callback) as session:
            yield session


async def discover_connected(client):
    entries = []
    capabilities = wire(client.server_capabilities)
    for kind, method, field, cap, maximum in [
        ('tool', client.list_tools, 'tools', 'tools', 200),
        ('resource', client.list_resources, 'resources', 'resources', 200),
        ('resource_template', client.list_resource_templates, 'resourceTemplates', 'resources', 200),
        ('prompt', client.list_prompts, 'prompts', 'prompts', 50),
    ]:
        if cap not in capabilities: continue
        cursor = None; seen = set(); names = set(); count = 0
        for _ in range(100):
            page = wire(await method(cursor=cursor))
            for item in page.get(field, []):
                name = item.get('uri') if kind == 'resource' else item.get('uriTemplate') if kind == 'resource_template' else item['name']
                if name in names: fail('INVALID_CATALOG', '同一服务目录中存在重复名称', 409)
                names.add(name); count += 1
                if count > maximum: fail('CATALOG_LIMIT', '服务目录超过已冻结的容量限制', 409)
                schema = item.get('inputSchema', {'type': 'object', 'properties': {}, 'additionalProperties': False})
                if kind == 'prompt':
                    schema = {'type': 'object', 'properties': {a['name']: {'type': 'string'} for a in item.get('arguments', [])},
                              'required': [a['name'] for a in item.get('arguments', []) if a.get('required')], 'additionalProperties': False}
                disabled = None
                try:
                    if kind == 'resource_template':
                        from .resources import template_schema
                        schema = template_schema(name)
                    validate_schema(schema)
                    if item.get('outputSchema'): validate_schema(item['outputSchema'])
                except Exception: disabled = 'UNSUPPORTED_SCHEMA'
                entries.append({'kind': kind, 'name': name, 'description': item.get('description', '')[:4000], 'input_schema': schema,
                    'output_schema': item.get('outputSchema'), 'schema_hash': digest(schema), 'raw': item, 'disabled': disabled,
                    'host_write': False})
            cursor = page.get('nextCursor')
            if not cursor: break
            if cursor in seen: fail('INVALID_CATALOG', '服务返回重复分页游标', 409)
            seen.add(cursor)
        else: fail('CATALOG_LIMIT', '目录分页超过上限', 409)
    return {'protocol_version': client.protocol_version, 'capabilities': capabilities, 'entries': entries}


async def discover(pid, config, server_id):
    with anyio.fail_after(20):
        async with connection(pid, config, server_id, 15) as client:
            return await discover_connected(client)


async def invoke(pid, config, server_id, entry, arguments, timeout, before_send, cancelled, continuation=None, elicitation_callback=None):
    """Re-discover before sending to detect schema changes. SDK session avoids hidden relist retries."""
    from mcp_types import InputResponses
    from pydantic import TypeAdapter
    value = None
    monitor_errors = []
    # The same deadline and cancellation cover pool waits, handshake, catalog
    # discovery and the call. A waiting caller does not own the shared session.
    with anyio.fail_after(timeout):
        with anyio.CancelScope() as scope:
            async def monitor():
                try:
                    while True:
                        if await run_io(cancelled, lane='monitor'):
                            scope.cancel()
                            return
                        await anyio.sleep(.1)
                except Exception as error:
                    monitor_errors.append(error)
                    scope.cancel()
            watcher = asyncio.create_task(monitor())
            try:
                async with connection(pid, config, server_id, timeout, elicitation_callback=elicitation_callback) as client:
                    catalog = await discover_connected(client)
                    current = next((x for x in catalog['entries'] if x['kind'] == entry['kind'] and x['name'] == entry['name']), None)
                    if not current or current['schema_hash'] != entry['schema_hash'] or current['output_schema'] != entry['output_schema']:
                        fail('SCHEMA_CHANGED', '远端工具合同与任务冻结目录不一致', 409)
                    if await run_io(cancelled, lane='monitor'):
                        raise InterruptedError('MCP调用已取消')
                    await run_io(before_send)
                    await anyio.lowlevel.checkpoint()
                    options = {'allow_input_required': True}
                    if continuation:
                        options.update(request_state=continuation['request_state'], input_responses=TypeAdapter(InputResponses).validate_python(continuation['input_responses']))
                    if entry['kind'] == 'tool': value = await client.session.call_tool(entry['name'], arguments, **options)
                    elif entry['kind'] == 'resource': value = await client.session.read_resource(entry['name'], **options)
                    elif entry['kind'] == 'resource_template':
                        from .resources import expand
                        value = await client.session.read_resource(expand(entry['name'], arguments), **options)
                    elif entry['kind'] == 'prompt': value = await client.session.get_prompt(entry['name'], arguments, **options)
                    else: fail('UNSUPPORTED_CAPABILITY', '不支持此操作类型')
            finally:
                watcher.cancel()
                with anyio.CancelScope(shield=True):
                    await asyncio.gather(watcher, return_exceptions=True)
        if monitor_errors: raise monitor_errors[0]
        if scope.cancel_called or value is None:
            raise InterruptedError('MCP调用已取消，远端执行结果待确认')
    return wire(value), catalog['protocol_version']


def sync(awaitable):
    from .connections import sync as run
    return run(awaitable)
