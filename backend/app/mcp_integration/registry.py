"""Project configuration revisions, bindings and authoritative task snapshots."""
from copy import deepcopy
from pathlib import Path
import hashlib
from .. import db, security, credential_service
from .contracts import ServerConfig, BindingPolicy, digest, money, fail
from .policy import validate_config


def owned(table, pid, identity):
    security.require_project(pid)
    if table not in ('mcp_servers', 'mcp_server_revisions', 'mcp_bindings', 'mcp_catalogs', 'mcp_calls', 'mcp_results', 'mcp_write_intents', 'mcp_jobs'):
        raise ValueError('Unknown MCP table')
    row = db.one(f'SELECT * FROM {table} WHERE id=? AND project_id=?', (identity, pid))
    if not row: fail('NOT_FOUND', 'MCP对象不存在', 404)
    return row


def servers(pid):
    security.require_project(pid)
    return [server(pid, row['id']) for row in db.rows('SELECT id FROM mcp_servers WHERE project_id=? ORDER BY created_at,id', (pid,))]


def server(pid, identity, revision_id=None):
    row = owned('mcp_servers', pid, identity)
    revision = owned('mcp_server_revisions', pid, revision_id or row['current_revision_id'])
    if revision['server_id'] != identity: fail('NOT_FOUND', '服务版本不匹配', 404)
    return {**row, 'revision': revision['revision'], 'revision_id': revision['id'], 'config': db.loads(revision['config_json'], {}),
            'credential_configured': bool(credential_service.read_secret('mcp:' + identity) or credential_service.read_secret('mcp-oauth:' + identity))}


def save_server(pid, body, identity=None):
    security.require_project(pid)
    body = dict(body)
    expected = body.pop('expected_revision', None)
    if identity:
        old = server(pid, identity)
        if expected != old['revision']: fail('REVISION_CONFLICT', '服务配置已变化', 409)
        config = ServerConfig.model_validate({**old['config'], **body}).model_dump()
        version = old['revision'] + 1
    else:
        config = ServerConfig.model_validate(body).model_dump(); version = 1
    if not config['builtin'] and config['transport'] == 'stdio' and not config['executable_sha256']:
        path = Path(config['command'])
        if path.is_absolute() and path.is_file(): config['executable_sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
    validate_config(config)
    identity = identity or db.uid(); revision_id = db.uid(); stamp = db.now()
    with db.transaction() as connection:
        if version == 1:
            connection.execute('INSERT INTO mcp_servers VALUES(?,?,?,?,?,?,?)', (identity, pid, config['name'], 'enabled', None, stamp, stamp))
        elif owned('mcp_servers', pid, identity)['current_revision_id'] != old['revision_id']:
            fail('REVISION_CONFLICT', '服务配置已被更新', 409)
        connection.execute('INSERT INTO mcp_server_revisions VALUES(?,?,?,?,?,?,?)', (revision_id, pid, identity, version, db.dumps(config), digest(config), stamp))
        connection.execute('UPDATE mcp_servers SET name=?,current_revision_id=?,updated_at=? WHERE id=?', (config['name'], revision_id, stamp, identity))
        db.audit(pid, 'mcp_server_revision', {'server_id': identity, 'revision': version})
    return server(pid, identity)


def binding(pid, identity):
    row = owned('mcp_bindings', pid, identity)
    row['policy'] = db.loads(row.pop('policy_json'), {})
    return row


def save_binding(pid, body, identity=None):
    body = dict(body); security.require_project(pid)
    old = binding(pid, identity) if identity else None
    expected = body.pop('expected_revision', None)
    if old and old['revision'] != expected: fail('REVISION_CONFLICT', '绑定配置已变化', 409)
    if set(body) - {'server_revision_id', 'enabled', 'policy'}: fail('INVALID_CONFIG', '绑定含未知字段')
    revision = owned('mcp_server_revisions', pid, body.get('server_revision_id', (old or {}).get('server_revision_id')))
    policy = BindingPolicy.model_validate(body.get('policy', old['policy'] if old else {})).model_dump()
    money(policy['max_cost']); money(policy['price_per_call'])
    if set(policy['operation_prices']) - set(policy['allowed_operations']): fail('INVALID_CONFIG', '单项报价只能引用已批准操作')
    for quote in policy['operation_prices'].values():
        if money(quote['max_cost']) < money(quote['price_per_call']): fail('INVALID_CONFIG', '单项累计预算不能小于一次预留上限')
    from .domains import BUSINESS
    if set(policy['business_ids']) - set(BUSINESS): fail('INVALID_CONFIG', '未知业务编号')
    if set(policy['business_operations']) - set(policy['business_ids']): fail('INVALID_CONFIG', '业务操作映射须先登记业务编号')
    if any('tool:' + operation not in policy['allowed_operations'] for operation in policy['business_operations'].values()): fail('INVALID_CONFIG', '业务映射只能引用已批准工具')
    if set(policy['business_argument_maps']) - set(policy['business_operations']): fail('INVALID_CONFIG', '参数映射缺少业务操作')
    for start, job in policy.get('job_contracts', {}).items():
        if set(job) - {'status_operation','cancel_operation','job_id_field','state_field','id_argument','result_field'} or not job.get('status_operation'):
            fail('INVALID_JOB_CONTRACT', '长任务需登记状态操作及明确字段映射')
        for operation in (start, job['status_operation'], job.get('cancel_operation')):
            if operation and 'tool:' + operation not in policy['allowed_operations']: fail('INVALID_JOB_CONTRACT', '任务操作必须属于已批准工具')
    if any(len(mapping.values()) != len(set(mapping.values())) for mapping in policy['business_argument_maps'].values()): fail('INVALID_CONFIG', '业务参数映射存在重名')
    if not set(policy['write_operations']).issubset(policy['allowed_operations']): fail('INVALID_CONFIG', '写操作必须在允许目录中')
    enabled = body.get('enabled', bool(old['enabled']) if old else True)
    if type(enabled) is not bool: fail('INVALID_CONFIG', '启用状态必须为布尔值')
    stamp = db.now(); identity = identity or db.uid()
    with db.transaction():
        if old:
            current = binding(pid, identity)
            if current['revision'] != expected: fail('REVISION_CONFLICT', '绑定配置已被更新', 409)
            db.execute('UPDATE mcp_bindings SET server_id=?,server_revision_id=?,revision=revision+1,enabled=?,policy_json=?,updated_at=? WHERE id=?',
                       (revision['server_id'], revision['id'], int(enabled), db.dumps(policy), stamp, identity))
        else:
            db.execute('INSERT INTO mcp_bindings VALUES(?,?,?,?,?,?,?,?,?)', (identity, pid, revision['server_id'], revision['id'], 1, int(enabled), db.dumps(policy), stamp, stamp))
        db.audit(pid, 'mcp_binding_saved', {'binding_id': identity})
    return binding(pid, identity)


def set_state(pid, identity, expected, state):
    with db.transaction():
        row = server(pid, identity)
        if row['revision'] != expected: fail('REVISION_CONFLICT', '服务配置已变化', 409)
        db.execute('UPDATE mcp_servers SET state=?,updated_at=? WHERE id=?', (state, db.now(), identity))
        if state != 'enabled':
            db.execute("UPDATE mcp_calls SET cancel_requested=1 WHERE project_id=? AND binding_id IN (SELECT id FROM mcp_bindings WHERE server_id=?) AND state NOT IN ('completed','failed_known','cancelled_before_send')", (pid, identity))
    return server(pid, identity)


def snapshot(pid):
    result = []
    for row in db.rows('SELECT id FROM mcp_bindings WHERE project_id=? AND enabled=1 ORDER BY id', (pid,)):
        item = binding(pid, row['id']); service = server(pid, item['server_id'], item['server_revision_id'])
        if service['state'] != 'enabled': continue
        if service['config']['account_fingerprint'] != server(pid, service['id'])['config']['account_fingerprint']: continue
        catalog = db.one('SELECT * FROM mcp_catalogs WHERE project_id=? AND server_revision_id=? AND complete=1 ORDER BY created_at DESC,id DESC LIMIT 1', (pid, item['server_revision_id']))
        if catalog: result.append({'binding': deepcopy(item), 'catalog_id': catalog['id'], 'catalog_hash': catalog['catalog_hash'], 'account_fingerprint': service['config']['account_fingerprint']})
    return {'version': 'mcp.snapshot.v1', 'bindings': result}


def bind_task(task):
    from ..ai_runtime.policy import frozen
    value = frozen(task).get('mcp') or {'version': 'mcp.snapshot.v1', 'bindings': []}
    db.execute('INSERT OR IGNORE INTO mcp_task_snapshots VALUES(?,?,?,?,?)', (task['id'], task['project_id'], db.dumps(value), digest(value), db.now()))
    return value


def task_snapshot(task):
    row = db.one('SELECT snapshot_json FROM mcp_task_snapshots WHERE task_id=? AND project_id=?', (task['id'], task['project_id']))
    return db.loads(row['snapshot_json'], {}) if row else bind_task(task)
