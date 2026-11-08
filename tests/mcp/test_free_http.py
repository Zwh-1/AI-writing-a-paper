"""Actual TLS listener and official SDK with isolated per-subject grants."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import ipaddress
import os
import socket
import ssl
import subprocess
import sys
import time

import httpx
import pytest
from test_workbench import client, project
from app import db
from app.config import ROOT
from app.mcp_integration import client as transport, server_access


def test_reverse_proxy_requires_explicit_host_and_keeps_origin_protection(client):
    from starlette.testclient import TestClient
    from app.mcp_integration.server import http_app
    pid = project(client, 'Proxy Host isolation')
    token = 'synthetic-host-token-' + 'x' * 32
    app = http_app(pid, token, json_response=True, free_suite=True, allowed_hosts=['mcp.example.org'])
    headers = {'Authorization': 'Bearer ' + token, 'Accept': 'application/json, text/event-stream'}
    initialize = {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-11-25', 'capabilities': {}, 'clientInfo': {'name': 'synthetic-proxy', 'version': '1'}}}
    with TestClient(app, base_url='https://mcp.example.org') as http:
        assert http.post('/mcp', headers=headers, json=initialize).status_code == 200
        assert http.post('/mcp', headers={**headers, 'Host': 'unapproved.example.org'}, json=initialize).status_code == 421
        assert http.post('/mcp', headers={**headers, 'Host': 'mcp.example.org:443'}, json=initialize).status_code == 421
        assert http.post('/mcp', headers={**headers, 'Origin': 'https://mcp.example.org'}, json=initialize).status_code == 403


@pytest.mark.parametrize('authority', ['*', '*.example.org', 'https://mcp.example.org', 'user@mcp.example.org', 'mcp.example.org/path', 'mcp.example.org:0', 'mcp.example.org:', '[::1', 'mcp.example.org\n'])
def test_reverse_proxy_rejects_ambiguous_host_configuration(authority):
    from app.mcp_integration.server import _http_hosts
    with pytest.raises(ValueError): _http_hosts([authority])


@contextmanager
def tls_server(pid, tmp_path):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'localhost')])
    cert = x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key()).serial_number(x509.random_serial_number()).not_valid_before(datetime.now(timezone.utc)-timedelta(minutes=1)).not_valid_after(datetime.now(timezone.utc)+timedelta(days=1)).add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]), critical=False).sign(key, hashes.SHA256())
    cert_path = tmp_path/'test-cert.pem'; key_path = tmp_path/'test-key.pem'
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM)); key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    with socket.socket() as sock: sock.bind(('127.0.0.1', 0)); port = sock.getsockname()[1]
    endpoint = f'https://127.0.0.1:{port}/mcp'
    env = {**os.environ, 'PAPER_DATA_DIR': str(db.DB_PATH.parent), 'PAPER_MCP_TOKEN': ''}
    process = subprocess.Popen([sys.executable, '-I', '-X', 'utf8', str(ROOT/'runner.py'), 'mcp-http', pid, '--free-suite', '--port', str(port), '--ssl-certfile', str(cert_path), '--ssl-keyfile', str(key_path)], env=env, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    try:
        deadline = time.monotonic()+20
        while time.monotonic()<deadline:
            if process.poll() is not None: pytest.fail('TLS MCP server exited')
            try:
                if httpx.get(endpoint, verify=ssl.create_default_context(cafile=str(cert_path)), timeout=.5, trust_env=False).status_code == 401: break
            except httpx.HTTPError: pass
            time.sleep(.05)
        else: pytest.fail('TLS server did not start')
        yield endpoint, cert_path
    finally:
        process.terminate()
        try: process.wait(timeout=5)
        except subprocess.TimeoutExpired: process.kill(); process.wait(timeout=5)


async def sdk_tool(endpoint, cert, token, tool, args):
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client
    import ssl
    context = ssl.create_default_context(cafile=str(cert))
    async with httpx2.AsyncClient(verify=context, headers={'Authorization': 'Bearer '+token}, trust_env=False) as http:
        async with Client(streamable_http_client(endpoint, http_client=http), mode='legacy', cache=None) as connected:
            return transport.wire(await connected.session.call_tool(tool, args))


def test_tls_real_sdk_separates_readonly_and_editor_and_revokes_immediately(client, tmp_path):
    pid = project(client, 'TLS授权项目')
    reader = server_access.create_grant(pid, {'subject': 'reader', 'permissions': []})
    editor = server_access.create_grant(pid, {'subject': 'editor', 'permissions': ['tasks:create']})
    with tls_server(pid, tmp_path) as (endpoint, cert):
        args = {'business_id': 'M28', 'arguments': {'expression': '6*7', 'operation': 'evaluate'}, 'request_key': 'sdk-free-task'}
        denied = transport.sync(sdk_tool(endpoint, cert, reader['token'], 'create_backend_task', args))
        assert denied.get('isError') is True, denied
        allowed = transport.sync(sdk_tool(endpoint, cert, editor['token'], 'create_backend_task', args))
        assert not allowed.get('isError'), allowed
        assert db.one("SELECT COUNT(*) n FROM tasks WHERE project_id=? AND kind='mcp_free_operation'", (pid,))['n'] == 1
        again = transport.sync(sdk_tool(endpoint, cert, editor['token'], 'create_backend_task', args))
        assert again['structuredContent']['id'] == allowed['structuredContent']['id']
        db.execute('UPDATE mcp_server_grants SET revoked=1 WHERE id=?', (editor['id'],))
        assert httpx.post(endpoint, verify=ssl.create_default_context(cafile=str(cert)), headers={'Authorization': 'Bearer '+editor['token']}, timeout=5, trust_env=False).status_code == 401
