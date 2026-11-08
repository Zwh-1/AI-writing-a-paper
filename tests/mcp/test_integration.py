"""Real official SDK, real subprocess, isolated SQLite; no paid or remote services."""
import json
import pytest
from fastapi import HTTPException
from test_workbench import client, project, file
from app import db, tasks, security
from app.mcp_integration import registry, catalog, executor, billing


def install(c, pid):
    response = c.post(f'/api/v1/projects/{pid}/integrations/mcp/builtin')
    assert response.status_code == 202, response.text
    task = response.json()
    tasks.run_one(task['id'])
    task = db.one('SELECT * FROM tasks WHERE id=?', (task['id'],))
    assert task['status'] == 'succeeded', task.get('error')
    return db.loads(task['result'], {})


def request(pid, installed, name='project_overview', arguments=None, key='test-call'):
    binding = registry.binding(pid, installed['binding_id'])
    return {'binding_id': binding['id'], 'expected_binding_revision': binding['revision'], 'catalog_id': installed['catalog_id'],
        'operation': {'kind': 'tool', 'name': name}, 'arguments': arguments or {}, 'purpose': 'research', 'idempotency_key': key}


def execute(pid, body):
    row = executor.prepare(pid, body)
    tasks.run_one(row['task_id'])
    return executor.get(pid, row['id'])


def test_builtin_real_stdio_discovery_call_and_replay(client):
    pid = project(client, '内置MCP隔离项目')
    installed = install(client, pid)
    assert installed['protocol_version'] == '2026-07-28'
    directory = catalog.get(pid, installed['catalog_id'])
    assert {e['kind'] for e in directory['entries']} == {'tool', 'resource', 'resource_template', 'prompt'}
    body = request(pid, installed)
    first = execute(pid, body)
    assert first['state'] == 'completed' and first['outcome'] == 'succeeded'
    assert first['result']['structured_data']['title'] == '内置MCP隔离项目'
    again = executor.prepare(pid, body)
    assert again['id'] == first['id']
    assert len(db.rows('SELECT * FROM mcp_call_attempts WHERE call_id=?', (first['id'],))) == 1
    assert billing.charge(pid) == 0


def test_cross_project_and_unapproved_tool_never_create_call(client):
    pid = project(client); other = project(client, '其他项目'); installed = install(client, pid)
    with pytest.raises(HTTPException) as error: executor.prepare(other, request(pid, installed))
    assert error.value.status_code == 404
    with pytest.raises(HTTPException): executor.prepare(pid, request(pid, installed, 'arbitrary_sql', {'sql': 'DROP TABLE projects'}))
    assert not db.rows('SELECT * FROM mcp_calls')


def test_source_permissions_and_cached_results_rechecked(client):
    pid = project(client); original = file(client, pid, '合成来源MCP权限测试文字。')
    installed = install(client, pid)
    source = db.one('SELECT id FROM sources WHERE file_id=?', (original['id'],))
    body = request(pid, installed, 'read_source', {'source_id': source['id']})
    first = execute(pid, body)
    assert first['outcome'] == 'succeeded' and first['result']['source_refs']
    db.execute("UPDATE files SET egress='local_only' WHERE id=?", (original['id'],))
    with pytest.raises(HTTPException) as error: executor.get(pid, first['id'])
    assert error.value.status_code == 403


def test_freeze_disable_and_idempotency_conflicts(client):
    pid = project(client); installed = install(client, pid)
    old_task = tasks.enqueue(pid, 'studio', {'action': 'fixture'})
    assert registry.task_snapshot(old_task)['bindings']
    body = request(pid, installed)
    first = executor.prepare(pid, body)
    with pytest.raises(HTTPException) as error: executor.prepare(pid, {**body, 'arguments': {'changed': True}})
    assert error.value.status_code == 409
    service = registry.server(pid, installed['server_id'])
    registry.set_state(pid, service['id'], service['revision'], 'disabled')
    tasks.run_one(first['task_id'])
    assert not db.rows('SELECT * FROM mcp_call_attempts')


def test_schema_rejects_nested_wrong_types_and_remote_refs(client):
    from app.mcp_integration.contracts import validate_arguments, validate_schema
    schema = {'type': 'object', '$defs': {'row': {'type': 'object', 'properties': {'x': {'type': ['integer', 'null']}}, 'required': ['x'], 'additionalProperties': False}},
              'properties': {'rows': {'type': 'array', 'items': {'$ref': '#/$defs/row'}}}, 'required': ['rows'], 'additionalProperties': False}
    validate_arguments(schema, {'rows': [{'x': 1}, {'x': None}]})
    with pytest.raises(HTTPException): validate_arguments(schema, {'rows': [{'x': '1'}]})
    with pytest.raises(HTTPException): validate_schema({'$ref': 'https://invalid.example/private-schema'})


def test_api_contract_errors_are_client_errors_and_redact_inputs(client):
    pid = project(client)
    response = client.post(f'/api/v1/projects/{pid}/integrations/mcp/servers', json={'name': '', 'unexpected': 'synthetic-secret-input'})
    assert response.status_code == 422 and response.json()['detail']['code'] == 'INVALID_CONTRACT'
    assert 'synthetic-secret-input' not in response.text
    assert not db.rows('SELECT * FROM mcp_servers')
    from app.mcp_integration.contracts import canonical
    with pytest.raises(HTTPException): canonical({'invalid': float('nan')})
