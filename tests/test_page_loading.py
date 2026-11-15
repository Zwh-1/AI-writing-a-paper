"""Large ledgers remain complete while read operations use bounded I/O."""
from collections import Counter

import pytest

from test_workbench import client, project
from test_expense_evidence import configured, seed
from app import db, security, expense_evidence as expense


def test_large_ledger_batches_credentials_and_connections(client, monkeypatch):
    pid = project(client)
    cfg = configured(monkeypatch, pid)
    for i in range(80):
        rid = seed(pid, cfg)
        db.execute('UPDATE generation_runs SET error=? WHERE id=?', ('expense-fixture-secret upstream error', rid))
    keys = Counter()
    def get_key(profile=''):
        keys[profile] += 1
        return 'expense-fixture-secret'
    monkeypatch.setattr(security, 'get_key', get_key)
    connections = []
    connect = db.connect
    def counted_connect():
        connections.append(1)
        return connect()
    monkeypatch.setattr(db, 'connect', counted_connect)
    result = expense.ledger(pid)
    assert len(result['runs']) == 80
    assert len(connections) == 1
    assert keys == Counter({'': 1, 'material-summary': 1, 'gpt-fallback': 1, 'image-generation': 1})
    assert all('expense-fixture-secret' not in r['error'] for r in result['runs'])


def test_redaction_masks_refresh_between_read_operations(client, monkeypatch):
    current = ['first-secret']
    monkeypatch.setattr(security, 'get_key', lambda profile='': current[0])
    with security.redaction_session():
        assert security.redact('first-secret') == '[已隐藏密钥]'
    current[0] = 'second-secret'
    with security.redaction_session():
        assert security.redact('second-secret') == '[已隐藏密钥]'
    assert security._REDACTION.get() is None


@pytest.mark.parametrize('version', ['v1', 'v2'])
def test_paginated_expenses_preserve_totals_filter_order_and_full_export(client, monkeypatch, version):
    pid = project(client)
    cfg = configured(monkeypatch, pid)
    for i in range(47):
        seed(pid, cfg, status='completed' if i % 3 else 'rejected')
    full = expense.ledger(pid)
    prefix = f'/api/{version}/projects/{pid}/expenses'
    def get(query=''):
        response = client.get(prefix + query)
        assert response.status_code == 200, response.text
        return response.json()['data'] if version == 'v2' else response.json()
    first = get('?limit=20&offset=0&filter=all')
    second = get('?limit=20&offset=20&filter=all')
    final = get('?limit=20&offset=40&filter=all')
    assert first['total_count'] == first['filtered_count'] == 47
    assert [r['id'] for page in (first, second, final) for r in page['runs']] == [r['id'] for r in full['runs']]
    for field in ('counts', 'by_currency', 'gap_count', 'all_actual_costs_verified'):
        assert first[field] == full[field]
    gaps = get('?limit=200&filter=gaps')
    assert [r['id'] for r in gaps['runs']] == [r['id'] for r in full['runs'] if r['gaps']]
    excluded = get('?limit=200&filter=excluded')
    assert all(r['kind'] == 'excluded' for r in excluded['runs'])
    assert excluded['filtered_count'] == full['counts']['excluded']
    assert first['closable_count'] == full['counts']['reservation']
    assert {r['id'] for r in first['closable_runs']} == {r['id'] for r in full['runs'] if r['kind'] == 'reservation'}
    assert len(get()['runs']) == 47
    exported = client.get(prefix + '/export')
    assert exported.status_code == 200
    assert len(exported.json()['runs']) == 47
    assert client.get(prefix + '?limit=201').status_code == 422
    assert client.get(prefix + '?offset=-1').status_code == 422
    assert client.get(prefix + '?filter=invalid').status_code == 422


def test_http_read_handler_reuses_connection_and_redaction_scope(client, monkeypatch):
    pid = project(client)
    original = security.require_project
    def require_project(identity):
        assert db._read_connection() is not None
        assert security._REDACTION.get() is not None
        return original(identity)
    monkeypatch.setattr(security, 'require_project', require_project)
    assert client.get(f'/api/v2/projects/{pid}').status_code == 200
