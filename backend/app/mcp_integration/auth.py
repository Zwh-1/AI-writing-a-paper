"""Official OAuth/PKCE implementation with encrypted token storage and one-use callbacks."""
from datetime import datetime, timedelta, timezone
import hashlib
import time
from urllib.parse import urlsplit, parse_qs
import anyio
from .. import db, credential_service
from .contracts import digest, fail
from . import registry, policy
from .io import run as run_io


class Storage:
    def __init__(self, identity, allow_scope_change=False, guard=None):
        self.key = 'mcp-oauth:' + identity
        self.allow_scope_change = allow_scope_change
        self.guard = guard
    def read(self): return db.loads(credential_service.read_secret(self.key), {})
    def save(self, values): credential_service.write_secret(self.key, db.dumps(values))
    def merge(self, values, *, fresh=False):
        from filelock import FileLock
        from ..config import DATA
        # Serialize the read/modify/write as well as the encrypted vault update.
        with db.transaction(), FileLock(str(DATA / ('.' + digest(self.key) + '.lock')), timeout=15):
            if self.guard: self.guard()
            saved = self.read()
            previous = saved.get('tokens', {})
            if 'tokens' in values and previous and not self.allow_scope_change and set((previous.get('scope') or '').split()) != set((values['tokens'].get('scope') or '').split()):
                fail('SCOPE_CHANGED', '刷新后的授权范围发生变化，请重新授权并确认绑定', 409)
            if fresh:
                saved.pop('tokens', None); saved.pop('saved_at', None)
            self.save({**saved, **values})
    async def get_tokens(self):
        from mcp.shared.auth import OAuthToken
        saved = await run_io(self.read)
        if not saved.get('tokens'): return None
        token = dict(saved['tokens'])
        if token.get('expires_in') is not None:
            token['expires_in'] = max(0, int(saved['saved_at'] + token['expires_in'] - time.time()))
        return OAuthToken.model_validate(token)
    async def set_tokens(self, tokens):
        await run_io(self.merge, {'tokens': tokens.model_dump(mode='json'), 'saved_at': time.time()})
    async def get_client_info(self):
        from mcp.shared.auth import OAuthClientInformationFull
        saved = (await run_io(self.read)).get('client_info')
        return OAuthClientInformationFull.model_validate(saved) if saved else None
    async def set_client_info(self, client_info):
        await run_io(self.merge, {'client_info': client_info.model_dump(mode='json')})


def callback_uri():
    from ..config import PORT
    return f'http://127.0.0.1:{PORT}/api/v1/mcp/oauth/callback'


def provider(pid, config, identity, auth_session=None):
    from mcp.client.auth.oauth2 import OAuthClientProvider
    from mcp.shared.auth import AuthorizationCodeResult, OAuthClientMetadata
    session_epoch = db.one('SELECT lease_epoch FROM mcp_auth_sessions WHERE id=?', (auth_session,)) if auth_session else None
    def guard():
        current = registry.server(pid, identity)
        if current['state'] != 'enabled' or digest(current['config']) != digest(config):
            fail('AUTH_REVOKED', '服务已停用或授权配置已变化', 409)
        if auth_session:
            row = db.one('SELECT a.*,t.status task_status,t.cancel_requested,t.attempt FROM mcp_auth_sessions a JOIN tasks t ON t.id=a.task_id WHERE a.id=? AND a.project_id=?', (auth_session, pid))
            if not row or row['state'] not in ('pending', 'awaiting_user', 'exchanging') or row['expires_at'] < db.now() or row['cancel_requested'] or row['task_status'] != 'running' or row['attempt'] != session_epoch['lease_epoch']:
                fail('AUTH_REVOKED', '授权会话已取消、过期或被新执行器接管', 409)
    def save_redirect(url, issuer):
        guard()
        if not auth_session: fail('AUTH_REQUIRED', 'OAuth需重新授权，请从服务设置发起', 409)
        policy.check_url(url, config)
        fields = parse_qs(urlsplit(url).query)
        state = fields.get('state', [''])[0]
        if not state or fields.get('code_challenge_method') != ['S256']: fail('AUTH_INVALID', '授权缺少state或S256 PKCE')
        with db.transaction():
            db.execute("UPDATE mcp_auth_sessions SET state_hash=?,issuer=?,authorization_url=?,state='awaiting_user' WHERE id=? AND project_id=? AND state='pending'",
                (hashlib.sha256(state.encode()).hexdigest(), issuer, url, auth_session, pid))
    async def redirect(url):
        issuer = str(oauth.context.oauth_metadata.issuer) if oauth.context.oauth_metadata else policy.origin(url)
        await run_io(save_redirect, url, issuer)
    def poll_callback():
        guard()
        session = db.one('SELECT * FROM mcp_auth_sessions WHERE id=? AND project_id=?', (auth_session, pid))
        if not session or session['expires_at'] < db.now() or session['state'] in ('cancelled', 'failed'): fail('AUTH_EXPIRED', '授权已取消或过期', 409)
        answer = credential_service.read_secret(session['secret_ref'])
        if answer:
            credential_service.write_secret(session['secret_ref'], '')
            return db.loads(answer, {})
    async def callback():
        while True:
            answer = await run_io(poll_callback)
            if answer is not None:
                return AuthorizationCodeResult.model_validate(answer)
            await anyio.sleep(.25)
    metadata = OAuthClientMetadata(client_name='砚台论文工作台', redirect_uris=[callback_uri()],
        grant_types=['authorization_code', 'refresh_token'], response_types=['code'], token_endpoint_auth_method='none', scope=config['oauth_scopes'] or None)
    storage = Storage(identity, allow_scope_change=bool(auth_session), guard=guard)
    if auth_session:
        # The user explicitly requested a new grant; do not reuse a valid token.
        storage.merge({}, fresh=True)
    oauth = OAuthClientProvider(config['endpoint'], metadata, storage, redirect_handler=redirect, callback_handler=callback)
    saved = storage.read()
    if saved.get('tokens', {}).get('expires_in') is not None:
        oauth.context.token_expiry_time = saved['saved_at'] + saved['tokens']['expires_in']
    context = saved.get('context', {})
    if context:
        from mcp.shared.auth import OAuthMetadata, ProtectedResourceMetadata
        oauth.context.oauth_metadata = OAuthMetadata.model_validate(context['oauth_metadata']) if context.get('oauth_metadata') else None
        oauth.context.protected_resource_metadata = ProtectedResourceMetadata.model_validate(context['protected_resource_metadata']) if context.get('protected_resource_metadata') else None
        oauth.context.auth_server_url = context.get('auth_server_url')
        oauth.context.protocol_version = context.get('protocol_version')
    return oauth


def save_context(oauth, identity):
    context = oauth.context; storage = context.storage
    storage.merge({'context': {
        'oauth_metadata': context.oauth_metadata.model_dump(mode='json') if context.oauth_metadata else None,
        'protected_resource_metadata': context.protected_resource_metadata.model_dump(mode='json') if context.protected_resource_metadata else None,
        'auth_server_url': context.auth_server_url, 'protocol_version': context.protocol_version}})


def begin(pid, identity, body):
    from .. import tasks
    server = registry.server(pid, identity)
    if body != {'expected_revision': server['revision']} or server['config']['auth_mode'] != 'oauth': fail('REVISION_CONFLICT', '服务版本或认证方式不匹配', 409)
    key = db.uid()
    with db.transaction():
        db.execute("UPDATE mcp_auth_sessions SET state='cancelled' WHERE project_id=? AND server_id=? AND state IN ('pending','awaiting_user')", (pid, identity))
        db.execute('INSERT INTO mcp_auth_sessions(id,project_id,server_id,state_hash,issuer,resource,secret_ref,expires_at) VALUES(?,?,?,?,?,?,?,?)',
            (key, pid, identity, digest(key), '', server['config']['endpoint'], 'mcp-auth:' + key, (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()))
        task = tasks.enqueue(pid, 'mcp_authorize', {'server_id': identity, 'revision_id': server['revision_id'], 'auth_session': key})
        db.execute('UPDATE mcp_auth_sessions SET task_id=? WHERE id=?', (task['id'], key))
    return {'id': key, 'task_id': task['id'], 'state': 'pending'}


def receive(state, code=None, issuer=None, error=None):
    if not state or len(state) > 512 or code and len(code) > 4000: fail('AUTH_INVALID', '授权回调无效', 400)
    with db.transaction():
        saved = db.one('SELECT * FROM mcp_auth_sessions WHERE state_hash=?', (hashlib.sha256(state.encode()).hexdigest(),))
        if not saved or saved['used_at'] or saved['expires_at'] < db.now() or saved['state'] != 'awaiting_user': fail('AUTH_INVALID', '授权state无效、已用或过期', 400)
        task = db.one('SELECT payload,status,cancel_requested,attempt FROM tasks WHERE id=? AND project_id=?', (saved['task_id'], saved['project_id']))
        service = registry.server(saved['project_id'], saved['server_id'])
        if not task or task['status'] != 'running' or task['cancel_requested'] or task['attempt'] != saved['lease_epoch'] or service['state'] != 'enabled' or service['revision_id'] != db.loads(task['payload'], {}).get('revision_id'):
            fail('AUTH_REVOKED', '授权任务或服务已变化，请重新授权', 400)
        if issuer and issuer.rstrip('/') != saved['issuer'].rstrip('/'): fail('AUTH_ISSUER_MISMATCH', '授权issuer不匹配', 400)
        if not code or error:
            db.execute("UPDATE mcp_auth_sessions SET state='cancelled',used_at=? WHERE id=?", (db.now(), saved['id']))
        else:
            credential_service.write_secret(saved['secret_ref'], db.dumps({'code': code, 'state': state, 'iss': issuer}))
            db.execute("UPDATE mcp_auth_sessions SET state='exchanging',used_at=? WHERE id=?", (db.now(), saved['id']))
    return {'received': True}


def status(pid, identity, session_id):
    registry.server(pid, identity)
    row = db.one('SELECT id,state,authorization_url,expires_at FROM mcp_auth_sessions WHERE project_id=? AND server_id=? AND id=?', (pid, identity, session_id))
    if not row: fail('NOT_FOUND', '授权会话不存在', 404)
    return row


def cancel(pid, identity, session_id):
    registry.server(pid, identity)
    with db.transaction():
        row = db.one('SELECT * FROM mcp_auth_sessions WHERE project_id=? AND server_id=? AND id=?', (pid, identity, session_id))
        if not row: fail('NOT_FOUND', '授权会话不存在', 404)
        if row['state'] in ('pending', 'awaiting_user', 'exchanging'):
            db.execute("UPDATE mcp_auth_sessions SET state='cancelled',authorization_url=NULL WHERE id=?", (session_id,))
            db.execute('UPDATE tasks SET cancel_requested=1 WHERE id=?', (row['task_id'],))
            credential_service.write_secret(row['secret_ref'], '')
    return status(pid, identity, session_id)


def run(task):
    from . import client
    payload = db.loads(task['payload'], {}); pid = task['project_id']
    saved = registry.server(pid, payload['server_id'], payload['revision_id'])
    with db.transaction():
        session = db.one('SELECT * FROM mcp_auth_sessions WHERE id=? AND project_id=?', (payload['auth_session'], pid))
        if not session or session['state'] != 'pending': fail('AUTH_REVOKED', '授权会话已取消或已处理', 409)
        db.execute('UPDATE mcp_auth_sessions SET lease_epoch=? WHERE id=?', (task['attempt'], session['id']))
    async def authorize():
        with anyio.fail_after(600):
            async with client.connection(pid, saved['config'], saved['id'], 30, payload['auth_session']) as connected:
                return await client.discover_connected(connected)
    try:
        result = client.sync(authorize())
        # A fresh authorization changes the account/scope identity. Existing
        # bindings cannot silently run under the newly granted account.
        with db.transaction():
            from .executor import assert_owner
            assert_owner(task)
            session = db.one('SELECT state FROM mcp_auth_sessions WHERE id=?', (payload['auth_session'],))
            if session['state'] != 'exchanging': fail('AUTH_REVOKED', '授权会话已取消', 409)
            current = registry.server(pid, saved['id'])
            if current['revision_id'] != saved['revision_id'] or current['state'] != 'enabled': fail('REVISION_CONFLICT', '授权期间服务配置发生变化', 409)
            registry.save_server(pid, {'expected_revision': saved['revision'], 'account_fingerprint': digest([payload['auth_session'], saved['config']['oauth_scopes']])}, saved['id'])
            db.execute("UPDATE mcp_auth_sessions SET state='authorized',authorization_url=NULL WHERE id=?", (payload['auth_session'],))
        return {'server_id': saved['id'], 'state': 'authorized', 'protocol_version': result['protocol_version']}
    except Exception:
        db.execute("UPDATE mcp_auth_sessions SET state='failed',authorization_url=NULL WHERE id=? AND state IN ('pending','awaiting_user','exchanging') AND lease_epoch=?", (payload['auth_session'], task['attempt']))
        fail('OAUTH_FAILED', '授权未完成，请重新发起；凭据不会进入普通任务日志', 409)
    finally:
        credential_service.write_secret('mcp-auth:' + payload['auth_session'], '')
