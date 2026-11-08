"""Trusted local control plane; inherited session/Origin/CSRF boundary applies."""
from fastapi import APIRouter, HTTPException
from .. import db, security, tasks, credential_service
from . import registry, catalog, executor, billing, domains
from .contracts import fail

router = APIRouter()
PREFIX = '/projects/{pid}/integrations/mcp'


@router.get('/mcp/oauth/callback')
def oauth_callback(state: str = '', code: str | None = None, iss: str | None = None, error: str | None = None):
    from fastapi.responses import HTMLResponse
    from .auth import receive
    receive(state, code, iss, error)
    return HTMLResponse('<!doctype html><meta charset="utf-8"><meta name="referrer" content="no-referrer"><p>授权回调已接收。请返回砚台工作台查看结果。</p>', headers={'Cache-Control': 'no-store', 'Content-Security-Policy': "default-src 'none'"})


@router.post(PREFIX + '/servers/{server_id}/authorization', status_code=202)
def begin_authorization(pid: str, server_id: str, body: dict):
    from .auth import begin
    return begin(pid, server_id, body)


@router.get(PREFIX + '/servers/{server_id}/authorization/{session_id}')
def read_authorization(pid: str, server_id: str, session_id: str):
    from .auth import status
    return status(pid, server_id, session_id)


@router.post(PREFIX + '/servers/{server_id}/authorization/{session_id}/actions/cancel')
def cancel_authorization(pid: str, server_id: str, session_id: str):
    from .auth import cancel
    return cancel(pid, server_id, session_id)


def rows(table, pid, limit=50, cursor=''):
    security.require_project(pid)
    if not 1 <= limit <= 100: fail('INVALID_PAGE', '分页条数为1至100')
    return db.rows(f'SELECT * FROM {table} WHERE project_id=? AND id>? ORDER BY id LIMIT ?', (pid, cursor, limit))


@router.get(PREFIX + '/servers')
def list_servers(pid: str): return registry.servers(pid)


@router.post(PREFIX + '/servers', status_code=201)
def add_server(pid: str, body: dict): return registry.save_server(pid, body)


@router.get(PREFIX + '/servers/{server_id}')
def get_server(pid: str, server_id: str): return registry.server(pid, server_id)


@router.patch(PREFIX + '/servers/{server_id}')
def edit_server(pid: str, server_id: str, body: dict): return registry.save_server(pid, body, server_id)


@router.post(PREFIX + '/servers/{server_id}/actions/disable')
def disable_server(pid: str, server_id: str, body: dict): return registry.set_state(pid, server_id, body.get('expected_revision'), 'disabled')


@router.post(PREFIX + '/servers/{server_id}/actions/enable')
def enable_server(pid: str, server_id: str, body: dict): return registry.set_state(pid, server_id, body.get('expected_revision'), 'enabled')


@router.delete(PREFIX + '/servers/{server_id}')
def archive_server(pid: str, server_id: str, expected_revision: int): return registry.set_state(pid, server_id, expected_revision, 'archived')


@router.post(PREFIX + '/servers/{server_id}/catalog-refresh', status_code=202)
@router.post(PREFIX + '/servers/{server_id}/actions/test', status_code=202)
def refresh_catalog(pid: str, server_id: str, body: dict):
    service = registry.server(pid, server_id)
    if body.get('expected_revision') != service['revision']: fail('REVISION_CONFLICT', '服务版本已变化', 409)
    return tasks.enqueue(pid, 'mcp_catalog', {'server_id': server_id, 'revision_id': service['revision_id']})


@router.get(PREFIX + '/servers/{server_id}/catalog')
def get_catalog(pid: str, server_id: str): return catalog.latest(pid, server_id)


@router.get(PREFIX + '/bindings')
def list_bindings(pid: str): return [registry.binding(pid, row['id']) for row in rows('mcp_bindings', pid, 100)]


@router.post(PREFIX + '/bindings', status_code=201)
def add_binding(pid: str, body: dict): return registry.save_binding(pid, body)


@router.get(PREFIX + '/bindings/{binding_id}')
def get_binding(pid: str, binding_id: str): return registry.binding(pid, binding_id)


@router.put(PREFIX + '/bindings/{binding_id}')
def edit_binding(pid: str, binding_id: str, body: dict): return registry.save_binding(pid, body, binding_id)


@router.put(PREFIX + '/servers/{server_id}/credentials', status_code=204)
def save_credentials(pid: str, server_id: str, body: dict):
    current = registry.server(pid, server_id)
    if set(body) - {'expected_revision', 'secret'} or body.get('expected_revision') != current['revision']:
        fail('REVISION_CONFLICT', '凭据操作与服务版本不匹配', 409)
    if current['config']['auth_mode'] != 'bearer': fail('AUTH_MODE_CONFLICT', '此服务不使用静态Bearer凭据')
    value = body.get('secret')
    if not isinstance(value, str) or '\n' in value or '\r' in value: fail('INVALID_SECRET', '凭据须为单行字符串')
    credential_service.write_secret('mcp:' + server_id, value)
    registry.save_server(pid, {'expected_revision': current['revision'], 'account_fingerprint': __import__('hashlib').sha256(value.encode()).hexdigest() if value else ''}, server_id)


@router.delete(PREFIX + '/bindings/{binding_id}/authorization', status_code=204)
def revoke(pid: str, binding_id: str):
    with db.transaction():
        item = registry.binding(pid, binding_id)
        service = registry.server(pid, item['server_id'])
        from .contracts import digest
        registry.save_server(pid, {'expected_revision': service['revision'], 'account_fingerprint': digest(['revoked', db.uid()])}, service['id'])
        credential_service.write_secret('mcp:' + item['server_id'], '')
        credential_service.write_secret('mcp-oauth:' + item['server_id'], '')
        db.execute("UPDATE mcp_auth_sessions SET state='cancelled',authorization_url=NULL WHERE project_id=? AND server_id=? AND state IN ('pending','awaiting_user','exchanging')", (pid, item['server_id']))
        registry.save_binding(pid, {'expected_revision': item['revision'], 'enabled': False}, binding_id)


@router.post(PREFIX + '/calls', status_code=202)
def create_call(pid: str, body: dict): return executor.prepare(pid, body)


@router.get(PREFIX + '/calls')
def list_calls(pid: str, limit: int = 50, cursor: str = ''):
    return [executor.get(pid, row['id'], False) for row in rows('mcp_calls', pid, limit, cursor)]


@router.get(PREFIX + '/calls/{call_id}')
def read_call(pid: str, call_id: str): return executor.get(pid, call_id)


@router.post(PREFIX + '/calls/{call_id}/actions/cancel')
def cancel_call(pid: str, call_id: str): return executor.cancel(pid, call_id)


@router.post(PREFIX + '/calls/{call_id}/inputs', status_code=202)
def submit_inputs(pid: str, call_id: str, body: dict):
    from .inputs import submit
    return submit(pid, call_id, body)


@router.post(PREFIX + '/imports/preview')
def preview_import(pid: str, body: dict): return domains.preview(pid, body['call_id'], body['kind'], body.get('item_index', 0))


@router.post(PREFIX + '/imports')
def commit_import(pid: str, body: dict): return domains.import_result(pid, body)


@router.post(PREFIX + '/write-intents', status_code=201)
def add_intent(pid: str, body: dict): return executor.intent(pid, body)


@router.post(PREFIX + '/write-intents/{intent_id}/decision')
def decide_intent(pid: str, intent_id: str, body: dict):
    with db.transaction():
        intent = registry.owned('mcp_write_intents', pid, intent_id)
        if intent['state'] != 'pending' or intent['expires_at'] < db.now(): fail('INTENT_EXPIRED', '授权意图已处理或过期', 409)
        if body.get('decision') not in ('approve', 'reject'): fail('INVALID_DECISION', '请选择批准或拒绝')
        state = 'approved' if body['decision'] == 'approve' else 'rejected'
        db.execute('UPDATE mcp_write_intents SET state=?,decision_at=? WHERE id=?', (state, db.now(), intent_id))
        db.audit(pid, 'mcp_write_intent_decision', {'intent_id': intent_id, 'decision': state, 'actor': 'authenticated_local_session'})
    return registry.owned('mcp_write_intents', pid, intent_id)


@router.get(PREFIX + '/costs')
def costs(pid: str, limit: int = 500, offset: int = 0): return billing.summary(pid, limit, offset)


@router.post(PREFIX + '/calls/{call_id}/cost-receipts')
def settle_cost(pid: str, call_id: str, body: dict): return billing.settle(pid, call_id, body)


@router.get(PREFIX + '/events')
def events(pid: str, call_id: str = ''):
    security.require_project(pid)
    if call_id: registry.owned('mcp_calls', pid, call_id)
    return db.rows('SELECT a.call_id,a.attempt_no,a.phase,a.started_at,a.sent_at,a.ended_at,a.failure_code,a.protocol_version FROM mcp_call_attempts a WHERE a.project_id=?' + (' AND a.call_id=?' if call_id else '') + ' ORDER BY a.started_at DESC LIMIT 200', (pid, call_id) if call_id else (pid,))


@router.get(PREFIX + '/metrics')
def metrics(pid: str):
    security.require_project(pid)
    return {'states': db.rows('SELECT state,COUNT(*) count FROM mcp_calls WHERE project_id=? GROUP BY state', (pid,)),
            'accepted_business_requirements': 0, 'verification': 'runtime_observation_only'}


@router.get(PREFIX + '/capabilities')
def capabilities(pid: str): return domains.status(pid)


@router.post(PREFIX + '/business/{business_id}/calls', status_code=202)
def create_business_call(pid: str, business_id: str, body: dict):
    from .adapters import prepare
    return prepare(pid, business_id, body)


@router.post(PREFIX + '/business/{business_id}/write-intents', status_code=201)
def business_write_intent(pid: str, business_id: str, body: dict):
    from .adapters import mapped_request
    request = mapped_request(pid, business_id, body)
    return {**executor.intent(pid, request), 'request': request}


@router.post(PREFIX + '/builtin', status_code=202)
def enable_builtin(pid: str):
    security.require_project(pid)
    with db.transaction():
        service = next((s for s in registry.servers(pid) if s['config']['builtin'] and s['state'] != 'archived'), None)
        if not service: service = registry.save_server(pid, {'name': '内置研究服务', 'builtin': True})
        elif service['state'] != 'enabled': registry.set_state(pid, service['id'], service['revision'], 'enabled')
        return tasks.enqueue(pid, 'mcp_setup', {'server_id': service['id']})


@router.get(PREFIX + '/providers')
def list_providers(pid: str):
    from .providers import catalog as provider_catalog
    return provider_catalog(pid)


@router.put(PREFIX + '/providers/{business_id}')
def configure_provider(pid: str, business_id: str, body: dict):
    from .providers import configure
    return configure(pid, business_id, body)


@router.get(PREFIX + '/usage-policy')
def usage_policy(pid: str):
    security.require_project(pid)
    return {'allow_metered_api': not db.setting('mcp_free_only:' + pid, True), 'subscription_services': 'demo_only'}


@router.put(PREFIX + '/usage-policy')
def save_usage_policy(pid: str, body: dict):
    security.require_project(pid)
    if set(body) != {'allow_metered_api'} or type(body['allow_metered_api']) is not bool: fail('INVALID_API_POLICY', '只接受allow_metered_api布尔值')
    db.set_setting('mcp_free_only:' + pid, not body['allow_metered_api'])
    db.audit(pid, 'mcp_api_usage_policy', body)
    return usage_policy(pid)


@router.put(PREFIX + '/providers/{business_id}/credentials', status_code=204)
def provider_credentials(pid: str, business_id: str, body: dict):
    from .providers import profile, configure
    saved = profile(pid, business_id)
    if set(body) != {'secret'} or not isinstance(body['secret'], str) or len(body['secret']) > 16000: fail('INVALID_SECRET', '凭据格式无效')
    # Changing credentials changes the account authority and requires a new
    # discovered/frozen provider profile before an old binding can be reused.
    configure(pid, business_id, {'expected_revision': saved['revision'], 'mode': saved['mode'], 'config': saved['config']})
    credential_service.write_secret(f'mcp-provider:{pid}:{business_id}', body['secret'])


@router.put(PREFIX + '/storage-key', status_code=204)
def storage_key(pid: str, body: dict):
    security.require_project(pid)
    import base64
    try:
        if set(body) != {'secret'} or len(base64.b64decode(body['secret'], validate=True)) != 32: raise ValueError()
    except (ValueError, KeyError, TypeError): fail('INVALID_ENCRYPTION_KEY', '备份密钥须为32字节base64')
    from .providers import profile, configure
    saved = profile(pid, 'M47')
    configure(pid, 'M47', {'expected_revision': saved['revision'], 'mode': saved['mode'], 'config': saved['config']})
    credential_service.write_secret(f'mcp-storage-key:{pid}', body['secret'])


@router.post(PREFIX + '/backup/bundle', status_code=201)
def create_backup_bundle(pid: str):
    from .. import knowledge_transfer, resource_refs
    from ..asset_service import snapshot
    from pathlib import Path
    security.require_project(pid)
    source_refs = [resource_refs.make(pid, 'file', row['id']) for row in db.rows('SELECT id FROM files WHERE project_id=?', (pid,))]
    source_refs += [resource_refs.make(pid, 'asset', row['id']) for row in db.rows('SELECT id FROM artifacts WHERE project_id=?', (pid,))]
    resource_refs.validate(pid, source_refs, remote=True)
    value = knowledge_transfer.export(pid)
    path = Path(value['path'])
    raw = path.read_bytes()
    if len(raw) > 5 * 1024 * 1024: fail('FILE_TOO_LARGE', '免费MCP备份传输限制5MiB；大项目请使用原项目导出下载')
    sha = security.put_blob(raw); identity = db.uid()
    with db.transaction():
        db.execute('INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)', (identity, pid, 'mcp-project-backup.zip', 'backup', sha,
            db.dumps({'classification': 'project_backup', 'source_project_id': pid, 'restoration_mode': 'fork_only', 'egress': 'selected_content', 'source_refs': source_refs}), db.now()))
        snapshot(pid, identity)
    return {'backup_bundle_ref': resource_refs.make(pid, 'asset', identity), 'sha256': sha, 'bytes': len(raw), 'download': value['download']}


@router.post(PREFIX + '/backup/fetch', status_code=201)
def fetch_encrypted_backup(pid: str):
    from .providers import profile
    from .free_sources import fetch
    from .. import resource_refs
    from ..asset_service import snapshot
    saved = profile(pid, 'M47'); cfg = saved['config']
    if not cfg.get('url'): fail('PROVIDER_CONFIG_REQUIRED', '先配置M47批准的WebDAV备份地址', 409)
    raw, headers = fetch(cfg['url'], cfg, secret_key=f'mcp-provider:{pid}:M47')
    if not raw.startswith(b'YANTAI-MCP-BACKUP-1\0'): fail('BACKUP_FORMAT_INVALID', '远端文件不是本项目格式的加密备份')
    identity = db.uid(); sha = security.put_blob(raw)
    with db.transaction():
        db.execute('INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)', (identity, pid, 'mcp-encrypted-backup.enc', 'backup', sha,
            db.dumps({'classification': 'encrypted_backup', 'etag': headers.get('etag'), 'egress': 'selected_content'}), db.now()))
        snapshot(pid, identity)
    return {'file_ref': resource_refs.make(pid, 'asset', identity), 'sha256': sha, 'etag': headers.get('etag')}


@router.post(PREFIX + '/backup/preview')
def preview_encrypted_backup(pid: str, body: dict):
    from .free_exchange import decrypt_backup
    from .. import knowledge_transfer
    import hashlib
    raw = decrypt_backup(pid, body['file_ref'], body.get('origin_project_id'))
    manifest, tables = knowledge_transfer.validate(raw)
    return {'sha256': hashlib.sha256(raw).hexdigest(), 'format': manifest.get('format'), 'tables': {name: len(rows) for name, rows in tables.items()}, 'automatically_restored': False}


@router.post(PREFIX + '/backup/restore')
def restore_encrypted_backup(pid: str, body: dict):
    from .free_exchange import decrypt_backup
    from .. import knowledge_transfer
    raw = decrypt_backup(pid, body['file_ref'], body.get('origin_project_id'))
    return knowledge_transfer.restore(raw, {'mode': 'fork', 'expected_sha256': body['expected_sha256'], 'title': body.get('title', 'MCP加密备份恢复')})


@router.get(PREFIX + '/jobs')
def list_jobs(pid: str):
    from .jobs import get
    return [get(pid, row['id']) for row in rows('mcp_jobs', pid)]


@router.get(PREFIX + '/jobs/{job_id}')
def read_job(pid: str, job_id: str):
    from .jobs import get
    return get(pid, job_id)


@router.get(PREFIX + '/jobs/{job_id}/result')
def final_job_result(pid: str, job_id: str):
    from .jobs import get, domain_call
    job = get(pid, job_id)
    return domain_call(pid, executor.authorized_result(pid, job['call_id']))['result']


@router.post(PREFIX + '/jobs/{job_id}/actions/{action}', status_code=202)
def job_action(pid: str, job_id: str, action: str, body: dict):
    if action == 'cancel-preview':
        from .jobs import cancel_intent
        return cancel_intent(pid, job_id, body['request_key'])
    from .jobs import action as run_action
    return run_action(pid, job_id, action, body['request_key'], body.get('intent_id'))


@router.get(PREFIX + '/server-grants')
def server_grants(pid: str):
    security.require_project(pid)
    return db.rows('SELECT id,subject,permissions_json,expires_at,revoked,created_at FROM mcp_server_grants WHERE project_id=?', (pid,))


@router.post(PREFIX + '/server-grants', status_code=201)
def add_server_grant(pid: str, body: dict):
    from .server_access import create_grant
    return create_grant(pid, body)


@router.delete(PREFIX + '/server-grants/{grant_id}', status_code=204)
def revoke_server_grant(pid: str, grant_id: str):
    security.require_project(pid)
    if not db.one('SELECT id FROM mcp_server_grants WHERE id=? AND project_id=?', (grant_id, pid)): fail('NOT_FOUND', '授权不存在', 404)
    db.execute('UPDATE mcp_server_grants SET revoked=1 WHERE id=?', (grant_id,))


@router.post(PREFIX + '/builtin/free-suite', status_code=202)
def enable_free_suite(pid: str):
    security.require_project(pid)
    with db.transaction():
        service = next((s for s in registry.servers(pid) if s['config']['builtin'] and s['state'] != 'archived'), None)
        if not service: service = registry.save_server(pid, {'name': '内置研究服务', 'builtin': True, 'free_suite': True})
        elif not service['config'].get('free_suite'):
            service = registry.save_server(pid, {'expected_revision': service['revision'], 'free_suite': True}, service['id'])
        if service['state'] != 'enabled': service = registry.set_state(pid, service['id'], service['revision'], 'enabled')
        if db.setting('mcp_free_only:' + pid, None) is None: db.set_setting('mcp_free_only:' + pid, True)
        return tasks.enqueue(pid, 'mcp_setup', {'server_id': service['id']})


def setup_builtin(task):
    pid = task['project_id']; service_id = db.loads(task['payload'], {})['server_id']
    service = registry.server(pid, service_id)
    if not service['config']['builtin']: fail('NOT_BUILTIN', '只能自动配置宿主内置服务', 403)
    found = catalog.refresh(pid, service_id)
    from .server import BUILTIN_BUSINESS
    from .self_hosted import OPERATIONS
    operations = dict(OPERATIONS)
    if service['config'].get('free_suite'):
        from .adapters import CONTRACTS
        operations.update({i: 'free_' + i.lower() for i in CONTRACTS if i not in operations})
    prices = {}
    if service['config'].get('free_suite'):
        from .providers import profile
        for business_id, operation in operations.items():
            saved = profile(pid, business_id)
            if saved['mode'] == 'api': prices['tool:' + operation] = {k: str(saved['config'][k]) for k in ('price_per_call', 'max_cost', 'currency', 'pricing_ref')}
    allowed = [e['kind'] + ':' + e['name'] for e in found['entries'] if not e['disabled'] and e['name'] not in ('create_backend_task', 'propose_manuscript_edit', 'cancel_backend_task')]
    writes = ['tool:free_m45', 'tool:free_m46', 'tool:free_m47', 'tool:free_m48'] if service['config'].get('free_suite') else []
    current = db.one('SELECT id FROM mcp_bindings WHERE project_id=? AND server_id=? ORDER BY created_at LIMIT 1', (pid, service_id))
    if current:
        binding = registry.binding(pid, current['id'])
        if binding['server_revision_id'] != service['revision_id'] or service['config'].get('free_suite') and (binding['policy']['business_operations'] != operations or binding['policy'].get('operation_prices', {}) != prices):
            binding = registry.save_binding(pid, {'expected_revision': binding['revision'], 'server_revision_id': service['revision_id'],
                'policy': {**binding['policy'], 'allowed_operations': allowed, 'write_operations': writes, 'business_ids': list(operations), 'business_operations': operations, 'operation_prices': prices}}, binding['id'])
    else:
        binding = registry.save_binding(pid, {'server_revision_id': service['revision_id'], 'policy': {
            'allowed_operations': allowed, 'write_operations': writes,
            'allowed_stages': ['research', 'chat', 'collect_materials', 'investigate', 'write', 'rules', 'review'],
            'resource_scopes': ['yantai://project/'], 'business_ids': list(operations) if service['config'].get('free_suite') else BUILTIN_BUSINESS, 'business_operations': operations, 'operation_prices': prices}})
    return {'server_id': service_id, 'binding_id': binding['id'], 'catalog_id': found['id'], 'protocol_version': found['protocol_version'], 'status': 'connected_not_business_accepted'}
