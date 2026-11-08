"""Real HTTP OAuth discovery, DCR, S256 exchange and refresh with a local issuer."""
import base64
from contextlib import contextmanager
import hashlib
import socket
import threading
import time
from urllib.parse import parse_qs, urlsplit, urlencode
import httpx
import pytest
import uvicorn
from fastapi import HTTPException
from starlette.responses import JSONResponse, RedirectResponse
from starlette.routing import Route
from test_workbench import client, project
from app import db, tasks, credential_service
from app.mcp_integration import auth, registry, catalog
from app.mcp_integration.server import build


@contextmanager
def issuer_server(pid):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0)); port = sock.getsockname()[1]
    origin = f'http://127.0.0.1:{port}'; endpoint = origin + '/mcp'
    state = {'tokens': 0, 'refreshes': 0, 'registrations': 0}
    async def resource(request): return JSONResponse({'resource': endpoint, 'authorization_servers': [origin], 'scopes_supported': ['research.read']})
    async def metadata(request): return JSONResponse({'issuer': origin, 'authorization_endpoint': origin + '/authorize', 'token_endpoint': origin + '/token',
        'registration_endpoint': origin + '/register', 'response_types_supported': ['code'], 'grant_types_supported': ['authorization_code', 'refresh_token'],
        'code_challenge_methods_supported': ['S256'], 'token_endpoint_auth_methods_supported': ['none'], 'authorization_response_iss_parameter_supported': True})
    async def register(request):
        state['registrations'] += 1
        return JSONResponse({**await request.json(), 'client_id': 'synthetic-client', 'client_id_issued_at': int(time.time())}, status_code=201)
    async def authorize(request):
        fields = dict(request.query_params)
        assert fields['code_challenge_method'] == 'S256' and fields['resource'] == endpoint
        state['challenge'] = fields['code_challenge']
        return RedirectResponse(fields['redirect_uri'] + '?' + urlencode({'state': fields['state'], 'code': 'synthetic-code', 'iss': origin}), status_code=302)
    async def token(request):
        fields = parse_qs((await request.body()).decode())
        assert fields['resource'] == [endpoint]
        if fields['grant_type'] == ['authorization_code']:
            challenge = base64.urlsafe_b64encode(hashlib.sha256(fields['code_verifier'][0].encode()).digest()).decode().rstrip('=')
            assert challenge == state['challenge'] and fields['code'] == ['synthetic-code']
            state['tokens'] += 1
        else:
            assert fields['grant_type'] == ['refresh_token'] and fields['refresh_token'] == ['synthetic-refresh-secret']
            state['refreshes'] += 1
        return JSONResponse({'access_token': 'synthetic-access-secret', 'token_type': 'Bearer', 'expires_in': 3600, 'refresh_token': 'synthetic-refresh-secret', 'scope': 'research.read'})
    mcp = build(pid).streamable_http_app(json_response=True)
    mcp.router.routes[:0] = [Route('/.well-known/oauth-protected-resource', resource), Route('/.well-known/oauth-protected-resource/mcp', resource),
        Route('/.well-known/oauth-authorization-server', metadata), Route('/register', register, methods=['POST']), Route('/authorize', authorize), Route('/token', token, methods=['POST'])]
    class Protected:
        async def __call__(self, scope, receive, send):
            if scope['type'] == 'http' and scope['path'] == '/mcp' and dict(scope['headers']).get(b'authorization') != b'Bearer synthetic-access-secret':
                await JSONResponse({'error': 'unauthorized'}, status_code=401, headers={'WWW-Authenticate': f'Bearer resource_metadata="{origin}/.well-known/oauth-protected-resource"'})(scope, receive, send)
            else: await mcp(scope, receive, send)
    server = uvicorn.Server(uvicorn.Config(Protected(), host='127.0.0.1', port=port, log_level='critical', access_log=False))
    thread = threading.Thread(target=server.run, daemon=True); thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline: time.sleep(.02)
        assert server.started
        yield endpoint, origin, state
    finally:
        server.should_exit = True; thread.join(timeout=5)


def test_real_oauth_pkce_tokens_are_encrypted_and_refresh_preserves_identity(client):
    pid = project(client)
    with issuer_server(pid) as (endpoint, origin, evidence):
        service = registry.save_server(pid, {'name': '本地OAuth协议夹具', 'transport': 'streamable_http', 'endpoint': endpoint, 'allowed_origins': [origin], 'allow_private': True, 'auth_mode': 'oauth', 'oauth_scopes': 'research.read'})
        pending = auth.begin(pid, service['id'], {'expected_revision': service['revision']})
        worker = threading.Thread(target=tasks.run_one, args=(pending['task_id'],), daemon=True); worker.start()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            saved = auth.status(pid, service['id'], pending['id'])
            if saved['state'] == 'awaiting_user': break
            if db.one('SELECT status FROM tasks WHERE id=?', (pending['task_id'],))['status'] == 'failed': pytest.fail('OAuth discovery failed')
            time.sleep(.05)
        else: pytest.fail('OAuth redirect not produced')
        redirect = httpx.get(saved['authorization_url'], trust_env=False).headers['location']
        query = parse_qs(urlsplit(redirect).query)
        wrong = client.get('/api/v1/mcp/oauth/callback', params={'state': query['state'][0], 'code': 'synthetic-code', 'iss': origin + '/wrong'})
        assert wrong.status_code == 400
        received = client.get('/api/v1/mcp/oauth/callback?' + urlsplit(redirect).query)
        assert received.status_code == 200
        assert client.get('/api/v1/mcp/oauth/callback?' + urlsplit(redirect).query).status_code == 400
        worker.join(timeout=20); assert not worker.is_alive()
        task = db.one('SELECT * FROM tasks WHERE id=?', (pending['task_id'],))
        assert task['status'] == 'succeeded', task['error']
        current = registry.server(pid, service['id'])
        assert current['revision'] == 2 and current['config']['account_fingerprint']
        assert evidence['tokens'] == evidence['registrations'] == 1
        vault = auth.Storage(service['id']); saved_tokens = vault.read()
        assert saved_tokens['tokens']['access_token'] == 'synthetic-access-secret'
        assert b'synthetic-access-secret' not in db.DB_PATH.read_bytes()
        saved_tokens['saved_at'] -= 4000; vault.save(saved_tokens)
        assert catalog.refresh(pid, service['id'])['protocol_version'] == '2026-07-28'
        assert evidence['refreshes'] == 1
        assert registry.server(pid, service['id'])['revision'] == 2
        # Explicit reauthorization must show consent even with a valid token.
        second = auth.begin(pid, service['id'], {'expected_revision': 2})
        reauthorizer = threading.Thread(target=tasks.run_one, args=(second['task_id'],), daemon=True); reauthorizer.start()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            state = auth.status(pid, service['id'], second['id'])
            if state['state'] == 'awaiting_user': break
            time.sleep(.05)
        else: pytest.fail('Explicit reauthorization reused old tokens instead of showing consent')
        query = parse_qs(urlsplit(state['authorization_url']).query)
        assert auth.cancel(pid, service['id'], second['id'])['state'] == 'cancelled'
        with pytest.raises(Exception): auth.receive(query['state'][0], 'synthetic-code', origin)
        reauthorizer.join(timeout=10); assert not reauthorizer.is_alive()
        assert not vault.read().get('tokens')
        assert evidence['tokens'] == 1 and registry.server(pid, service['id'])['revision'] == 2
