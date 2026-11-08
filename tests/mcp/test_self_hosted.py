from pathlib import Path
import pytest
from fastapi import HTTPException
from test_workbench import client, project, file
from test_integration import install, request, execute
from app import db, tasks, resource_refs, project_memory, reference_service, knowledge_transfer, security, workspace_maintenance
from app.mcp_integration import adapters, executor, registry


def business(pid, configured, identity, arguments):
    body = request(pid, configured, key='domain:' + identity)
    body.pop('operation'); body['arguments'] = arguments
    row = adapters.prepare(pid, identity, body)
    tasks.run_one(row['task_id'])
    result = executor.get(pid, row['id'])
    assert result['state'] == 'completed' and result['outcome'] == 'succeeded', result
    return result


def test_local_business_providers_use_real_terms_memory_passages_ledger_and_products(client):
    pid = project(client); configured = install(client, pid)
    original = file(client, pid, '合成研究原文：作者决定需要保留冲突，不能覆盖来源范围。')
    reference = reference_service.save(pid, {'title': '合成书目'}, original['id'])
    db.execute('INSERT INTO terms VALUES(?,?,?,?)', (db.uid(), pid, '模型上下文协议', 'Model Context Protocol'))
    for text in ('采用本地检索', '采用远端检索'):
        project_memory.save_memory(pid, {'kind': 'author_decision', 'subject': '检索方式', 'text': text})
    reading = business(pid, configured, 'M14', {'question': '来源范围', 'reference_refs': [resource_refs.make(pid, 'reference', reference['id'])]})
    assert reading['result']['domain_data']['passages'] and reading['result']['source_refs']
    glossary = business(pid, configured, 'M15', {'term': '模型上下文协议'})
    assert glossary['result']['domain_data']['entries'][0]['en'] == 'Model Context Protocol'
    memory = business(pid, configured, 'M26', {'query': '检索', 'conversation_scope': []})
    assert len(memory['result']['domain_data']['decisions']) == 2 and memory['result']['domain_data']['conflicts']
    for identity, args in [('M17', {'entity_query': '合成', 'namespace': 'literature'}),
                           ('M18', {'page_scope': 'project'}), ('M50', {'account_scope': 'project'}),
                           ('M51', {'project_scope': 'project'}), ('M52', {'external_catalog_scope': 'project'})]:
        business(pid, configured, identity, args)
    assert db.one('SELECT COUNT(*) n FROM generation_runs')['n'] == 0


def test_domain_reference_is_checked_before_sending_or_creating_call(client):
    pid = project(client); other = project(client, '另一项目'); configured = install(client, pid)
    foreign = file(client, other, '不得跨项目传送的合成来源。')
    ref = reference_service.save(other, {'title': '外项目书目'}, foreign['id'])
    body = request(pid, configured); body.pop('operation')
    with pytest.raises(HTTPException): adapters.prepare(pid, 'M14', {**body, 'arguments': {'question': '跨项目', 'reference_refs': [resource_refs.make(other, 'reference', ref['id'])]}})
    assert not db.rows('SELECT * FROM mcp_calls')


def test_transfer_and_gc_preserve_mcp_blobs_restore_disables_calls_and_keeps_raw_bytes(client):
    pid = project(client); configured = install(client, pid)
    first = execute(pid, request(pid, configured))
    raw = db.one('SELECT raw_blob FROM mcp_results WHERE call_id=?', (first['id'],))['raw_blob']
    immutable = security.safe_object(raw).read_bytes()
    attachment = security.put_blob(b'synthetic unattached binary')
    saved = db.one('SELECT * FROM mcp_results WHERE call_id=?', (first['id'],))
    from app.mcp_integration.contracts import canonical
    normalized = first['result']; normalized['content'].append({'kind': 'attachment', 'blob_sha256': attachment})
    nested = security.put_blob(canonical(normalized).encode())
    db.execute('UPDATE mcp_results SET normalized_blob=? WHERE id=?', (nested, saved['id']))
    preview = workspace_maintenance.orphan_objects()
    assert attachment not in {row['sha256'] for row in preview['items']}
    pending = executor.prepare(pid, request(pid, configured, key='pending-transfer'))
    bundle = knowledge_transfer.export(pid)
    import zipfile
    with zipfile.ZipFile(bundle['path']) as archive:
        assert archive.read('objects/' + attachment) == b'synthetic unattached binary'
        assert 'mcp_auth_sessions' not in knowledge_transfer.validate(Path(bundle['path']).read_bytes())[1]
    restored = knowledge_transfer.restore(Path(bundle['path']).read_bytes(), {'mode': 'fork', 'expected_sha256': bundle['sha256'], 'title': 'MCP合成恢复项目'})
    assert restored['project_id'] != pid and not restored['foreign_key_errors']
    assert all(row['state'] == 'disabled' for row in registry.servers(restored['project_id']))
    assert not db.rows('SELECT id FROM mcp_bindings WHERE project_id=? AND enabled=1', (restored['project_id'],))
    assert db.one("SELECT state FROM mcp_calls WHERE project_id=? AND state='needs_review'", (restored['project_id'],))
    forked = db.one('SELECT raw_blob FROM mcp_results WHERE project_id=?', (restored['project_id'],))
    assert forked['raw_blob'] == raw and security.safe_object(raw).read_bytes() == immutable
    assert executor.get(pid, pending['id'])['state'] == 'prepared'


def test_backup_copy_revokes_services_and_pending_effects_without_changing_original(client):
    import sqlite3
    from app import exports
    pid = project(client); configured = install(client, pid)
    call = executor.prepare(pid, request(pid, configured))
    backup = exports.backup()
    result = exports.restore_backup((exports.DATA / 'backups' / backup['filename']).read_bytes())
    with sqlite3.connect(Path(result['restored_data_directory']) / 'workbench.sqlite3') as copy:
        assert copy.execute('SELECT state FROM mcp_servers').fetchone()[0] == 'disabled'
        assert copy.execute('SELECT enabled FROM mcp_bindings').fetchone()[0] == 0
        assert copy.execute('SELECT state FROM mcp_calls').fetchone()[0] == 'needs_review'
        assert not copy.execute('SELECT * FROM mcp_auth_sessions').fetchall()
    assert executor.get(pid, call['id'])['state'] == 'prepared'
    assert registry.server(pid, configured['server_id'])['state'] == 'enabled'
