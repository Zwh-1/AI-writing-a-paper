"""Immutable complete catalogs. Model aliases are scoped to the binding."""
from .. import db, security
from . import registry, client
from .contracts import digest, fail


def refresh(pid, server_id):
    service = registry.server(pid, server_id)
    if service['state'] != 'enabled': fail('MCP_DISABLED', '服务已停用', 409)
    result = client.sync(client.discover(pid, service['config'], server_id))
    stamp = digest(result); identity = db.uid()
    raw = security.put_blob(db.dumps(result).encode('utf-8'))
    with db.transaction():
        # Compare again after network I/O, without holding a database write lock.
        current = registry.server(pid, server_id)
        if current['revision_id'] != service['revision_id'] or current['state'] != 'enabled':
            fail('REVISION_CONFLICT', '目录发现期间服务配置发生变化', 409)
        existing = db.one('SELECT id FROM mcp_catalogs WHERE project_id=? AND server_revision_id=? AND catalog_hash=?', (pid, service['revision_id'], stamp))
        if existing: return get(pid, existing['id'])
        db.execute('INSERT INTO mcp_catalogs VALUES(?,?,?,?,?,?,?,?,?)',
            (identity, pid, service['revision_id'], result['protocol_version'], stamp, raw, db.dumps(result['entries']), 1, db.now()))
    return get(pid, identity)


def get(pid, identity):
    row = registry.owned('mcp_catalogs', pid, identity)
    row['entries'] = db.loads(row.pop('entries_json'), [])
    return row


def latest(pid, server_id):
    service = registry.server(pid, server_id)
    row = db.one('SELECT id FROM mcp_catalogs WHERE project_id=? AND server_revision_id=? ORDER BY created_at DESC,id DESC LIMIT 1', (pid, service['revision_id']))
    return get(pid, row['id']) if row else None


def tools_for_task(task, purpose):
    result = []
    for item in registry.task_snapshot(task).get('bindings', []):
        frozen = item['binding']; current = registry.binding(task['project_id'], frozen['id'])
        service = registry.server(task['project_id'], frozen['server_id'], frozen['server_revision_id'])
        if not current['enabled'] or service['state'] != 'enabled' or current['revision'] != frozen['revision']: continue
        if service['config']['account_fingerprint'] != registry.server(task['project_id'], service['id'])['config']['account_fingerprint']: continue
        if purpose not in frozen['policy']['allowed_stages']: continue
        for entry in get(task['project_id'], item['catalog_id'])['entries']:
            if entry['kind'] != 'tool' or entry['disabled'] or 'tool:' + entry['name'] not in frozen['policy']['allowed_operations']: continue
            alias = 'mcp__' + digest(frozen['id'])[:8] + '__' + digest(entry['name'])[:20]
            result.append({'alias': alias, 'binding': frozen, 'catalog_id': item['catalog_id'], 'entry': entry,
                'schema': {'type': 'function', 'function': {'name': alias,
                    'description': (service['name'] + '：' + entry['description'])[:1500], 'parameters': entry['input_schema']}}})
    if len({r['alias'] for r in result}) != len(result): fail('ALIAS_CONFLICT', '工具别名发生冲突', 409)
    return result
