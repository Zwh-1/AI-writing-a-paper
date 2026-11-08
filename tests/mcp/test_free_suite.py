"""Free-suite acceptance tests: real local calls plus paid zero-request demos."""
import base64
import json
import pytest

from test_workbench import client, project
from test_integration import install as legacy_install
from app import db, tasks
from app.mcp_integration import registry, adapters, executor, providers


def setup_free(c, pid):
    response = c.post(f'/api/v1/projects/{pid}/integrations/mcp/builtin/free-suite')
    assert response.status_code == 202, response.text
    task = response.json()
    tasks.run_one(task['id'])
    row = db.one('SELECT * FROM tasks WHERE id=?', (task['id'],))
    assert row['status'] == 'succeeded', row.get('error')
    return db.loads(row['result'], {})


def call_business(pid, installed, identity, arguments, key):
    binding = registry.binding(pid, installed['binding_id'])
    row = adapters.prepare(pid, identity, {
        'binding_id': binding['id'], 'expected_binding_revision': binding['revision'],
        'catalog_id': installed['catalog_id'], 'arguments': arguments,
        'purpose': 'research', 'source_refs': [], 'idempotency_key': key,
    })
    tasks.run_one(row['task_id'])
    return executor.get(pid, row['id'])


def test_free_suite_registers_every_business_contract_and_executes_local_calculation(client):
    pid = project(client, '免费套件合同项目')
    installed = setup_free(client, pid)
    directory = db.loads(db.one('SELECT entries_json FROM mcp_catalogs WHERE id=?', (installed['catalog_id'],))['entries_json'])
    tools = {item['name'] for item in directory if item['kind'] == 'tool'}
    assert len([name for name in tools if name.startswith('free_m')]) == 45
    assert len(tools) == 73
    result = call_business(pid, installed, 'M28', {'expression': '2 + 3 * 4', 'operation': 'evaluate'}, 'free-m28')
    assert result['state'] == 'completed' and result['outcome'] == 'succeeded'
    data = result['result']['domain_data']
    assert data['result']['value'] == 14 and data['reproduction']['dimensional_analysis_performed'] is False
    assert data['provider_receipt']['price'] == '0'


@pytest.mark.parametrize('identity,arguments', [('M30', {'image_brief_ref': {}, 'provider': 'commercial-image'}), ('M40', {'manuscript_snapshot': {}, 'check_kind': 'similarity', 'authorized_account': 'demo'})])
def test_paid_contract_is_demo_only_and_cannot_be_adopted_or_networked(client, identity, arguments):
    pid = project(client, '收费能力演示项目')
    installed = setup_free(client, pid)
    result = call_business(pid, installed, identity, arguments, 'demo-' + identity)
    assert result['state'] == 'completed' and result['outcome'] == 'succeeded'
    data = result['result']['domain_data']
    assert data['demo'] is True and data['interface']['paid_calls'] == 0
    assert data['not_research_evidence'] is True
    # The paid demo remains visibly classified and cannot enter a typed domain.
    assert result['result']['verification']['kind'] == 'demonstration_only'


def test_free_provider_rejects_secrets_and_nonzero_pricing(client):
    pid = project(client)
    response = client.put(f'/api/v1/projects/{pid}/integrations/mcp/providers/M09', json={'mode': 'free', 'config': {'price_per_call': '1'}, 'expected_revision': 0})
    assert response.status_code == 403
    response = client.put(f'/api/v1/projects/{pid}/integrations/mcp/providers/M09', json={'mode': 'free', 'config': {'api_key': 'should-not-be-here'}, 'expected_revision': 0})
    assert response.status_code == 422


def test_cost_summary_is_full_history_with_paginated_entries(client):
    pid = project(client)
    # A synthetic ledger is sufficient here; no provider call or paid account is used.
    installed = legacy_install(client, pid)
    for index in range(501):
        call_id = db.uid()
        db.execute('INSERT INTO mcp_calls(id,project_id,logical_key,request_hash,request_json,binding_id,binding_revision,catalog_id,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                   (call_id, pid, 'ledger-' + str(index), 'hash-' + str(index), '{}', installed['binding_id'], 1, installed['catalog_id'], 'completed', db.now(), db.now()))
        db.execute('INSERT INTO mcp_cost_entries VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                   (db.uid(), pid, call_id, None, 'actual', '0', 'CNY', 'settled', 'test', None, db.now()))
    page = client.get(f'/api/v1/projects/{pid}/integrations/mcp/costs?limit=500&offset=0')
    assert page.status_code == 200 and page.json()['total_entries'] == 501
    assert page.json()['next_offset'] == 500
    tail = client.get(f'/api/v1/projects/{pid}/integrations/mcp/costs?limit=500&offset=500')
    assert tail.status_code == 200 and len(tail.json()['entries']) == 1
