"""Wire-level protocol matrix against the real project provider and official SDK."""
from contextlib import contextmanager
import os
import secrets
import socket
import subprocess
import sys
import time
import httpx
import pytest
from test_workbench import client, project
from app import db, credential_service
from app.config import ROOT
from app.mcp_integration import client as transport, registry


@contextmanager
def hosted(pid, json_response=False):
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0)); port = listener.getsockname()[1]
    token = secrets.token_urlsafe(40)
    env = {**os.environ, 'PAPER_DATA_DIR': str(db.DB_PATH.parent), 'PAPER_MCP_TOKEN': token, 'PYTHONIOENCODING': 'utf-8'}
    command = [sys.executable, '-I', '-X', 'utf8', str(ROOT / 'runner.py'), 'mcp-http', pid, '--port', str(port)]
    if json_response: command.append('--json-response')
    process = subprocess.Popen(command, env=env, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    endpoint = f'http://127.0.0.1:{port}/mcp'
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if process.poll() is not None: pytest.fail('MCP HTTP provider exited during startup')
            try:
                if httpx.get(endpoint, timeout=.5, trust_env=False).status_code == 401: break
            except httpx.HTTPError: pass
            time.sleep(.05)
        else: pytest.fail('MCP HTTP provider did not start')
        yield endpoint, token
    finally:
        process.terminate()
        try: process.wait(timeout=5)
        except subprocess.TimeoutExpired: process.kill(); process.wait(timeout=5)


async def round_trip(pid, config, identity):
    async with transport.connection(pid, config, identity) as connected:
        directory = await transport.discover_connected(connected)
        tools = {entry['name'] for entry in directory['entries'] if entry['kind'] == 'tool'}
        assert 'project_overview' in tools
        assert {entry['kind'] for entry in directory['entries']} == {'tool', 'resource', 'resource_template', 'prompt'}
        tool = transport.wire(await connected.session.call_tool('project_overview', {}))
        resource = transport.wire(await connected.session.read_resource('yantai://project/terms'))
        prompt = transport.wire(await connected.session.get_prompt('evidence_workflow', {'question': '隔离测试'}))
        assert tool['structuredContent']['project_id'] == pid
        assert resource['contents'][0]['uri'] == 'yantai://project/terms'
        assert '隔离测试' in prompt['messages'][0]['content']['text']
        return directory['protocol_version']


@pytest.mark.parametrize('mode,version', [('2026-07-28', '2026-07-28'), ('legacy', '2025-11-25')])
def test_stdio_generations(client, mode, version):
    pid = project(client)
    server = registry.save_server(pid, {'name': '协议矩阵', 'builtin': True, 'protocol_mode': mode})
    assert transport.sync(round_trip(pid, server['config'], server['id'])) == version


@pytest.mark.parametrize('mode,version', [('2026-07-28', '2026-07-28'), ('legacy', '2025-11-25')])
@pytest.mark.parametrize('json_response', [True, False], ids=['JSON', 'SSE'])
def test_http_generations_and_response_modes(client, mode, version, json_response):
    pid = project(client)
    with hosted(pid, json_response) as (endpoint, token):
        server = registry.save_server(pid, {'name': 'HTTP协议矩阵', 'transport': 'streamable_http', 'endpoint': endpoint,
            'allowed_origins': [endpoint.removesuffix('/mcp')], 'allow_private': True, 'auth_mode': 'bearer', 'protocol_mode': mode})
        credential_service.write_secret('mcp:' + server['id'], token)
        assert httpx.get(endpoint, trust_env=False).status_code == 401
        assert httpx.get(endpoint, headers={'Authorization': 'Bearer wrong'}, trust_env=False).status_code == 401
        assert httpx.get(endpoint, headers={'Authorization': 'Bearer ' + token, 'Origin': 'https://evil.invalid'}, trust_env=False).status_code == 403
        assert transport.sync(round_trip(pid, server['config'], server['id'])) == version
