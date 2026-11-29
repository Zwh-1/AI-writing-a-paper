"""Grouping and compact reads preserve accounting and evidence boundaries."""
import hashlib
import json
from decimal import Decimal
import pytest
from test_workbench import client, project
from test_expense_evidence import configured, seed, import_tariff
from app import db, expense_evidence as expense, expense_ledger_read as read, security


def test_compact_projection_preserves_identity_presence_and_omits_large_context(client, monkeypatch):
    pid = project(client); cfg = configured(monkeypatch, pid)
    a = seed(pid, cfg, extra={'unused_context': 'secret-context-' * 10000})
    b = seed(pid, cfg, extra={'actual_provider': None})
    rows = {r['id']: r for r in read.runs(pid)}
    assert 'unused_context' not in rows[a]['manifest']
    assert 'actual_provider' not in rows[a]['manifest']
    assert 'actual_provider' in rows[b]['manifest'] and rows[b]['manifest']['actual_provider'] is None
    assert len(db.dumps(rows[a]['manifest'])) < 3000
    from app.provider_identity import effective
    assert effective(rows[a])['source'] == 'legacy_requested'
    assert effective(rows[b])['source'] == 'actual'


def test_grouped_page_preserves_counts_currency_and_unknown_amounts(client, monkeypatch):
    pid = project(client); cfg = configured(monkeypatch, pid)
    for _ in range(14): seed(pid, cfg, status='outcome_unknown')
    seed(pid, {**cfg, 'currency': 'CNY'}, cost=1.)
    original = expense.ledger(pid)
    response = client.get(f'/api/v1/projects/{pid}/expenses?view=grouped&limit=10')
    assert response.status_code == 200, response.text
    page = response.json()
    assert page['total_count'] == 15 and page['summary_count'] == 2
    assert page['by_currency'] == original['by_currency']
    assert page['runs'] == page['closable_runs'] == page['evidence_records'] == []
    assert sum(g['count'] for g in page['summaries']) == 15
    group = next(g for g in page['summaries'] if g['kind'] == 'reservation')
    assert group['unknown_amount_count'] == 14 and group['known_amount'] == 0
    rows = client.get(f'/api/v1/projects/{pid}/expenses?limit=10&summary_id={group["summary_id"]}').json()
    assert rows['filtered_count'] == 14 and len(rows['runs']) == 10
    assert all(r['kind'] == 'reservation' and r['currency'] == 'USD' for r in rows['runs'])
    second = client.get(f'/api/v1/projects/{pid}/expenses?limit=10&offset=10&summary_id={group["summary_id"]}').json()
    assert len(second['runs']) == 4
    assert not {r['id'] for r in rows['runs']} & {r['id'] for r in second['runs']}
    assert len(client.get(f'/api/v1/projects/{pid}/expenses/export').json()['runs']) == 15


def test_groups_keep_accounts_apart_and_count_bill_once(client, monkeypatch):
    pid = project(client); cfg = configured(monkeypatch, pid)
    a = seed(pid, cfg); b = seed(pid, cfg)
    seed(pid, cfg, extra={'credential_hash': 'another-account'})
    db.execute('INSERT INTO generation_billing_groups VALUES(?,?,?,?,?,?,?,?,?,?)',
               ('bill', pid, cfg['base_url'], 'hash', cfg['model'], .5, 'USD', a, '{}', db.now()))
    for rid in (a, b): db.execute('INSERT INTO generation_billing_group_runs VALUES(?,?)', (rid, 'bill'))
    page = client.get(f'/api/v1/projects/{pid}/expenses?view=grouped&limit=10').json()
    bill = next(g for g in page['summaries'] if g['kind'] == 'group_bill')
    assert bill['count'] == 2 and bill['budget_occupation'] == .5
    assert bill['unknown_amount_count'] == 2 and bill['known_amount'] == 0
    assert sum(Decimal(str(g['budget_occupation'])) for g in page['summaries']) == Decimal('2.5')
    bills = client.get(f'/api/v1/projects/{pid}/expenses?view=bills').json()
    assert bills['records'][0]['requests'] == 2 and bills['records'][0]['amount'] == .5
    seed(pid, cfg, extra={'credential_hash': 'third-account'})
    page = client.get(f'/api/v1/projects/{pid}/expenses?view=grouped&limit=10').json()
    assert len([g for g in page['summaries'] if g['kind'] == 'reservation']) == 2


def test_tariff_validated_once_per_read_and_tampering_detected_next_read(client, monkeypatch):
    pid = project(client); cfg = configured(monkeypatch, pid); import_tariff(client, pid, cfg)
    for _ in range(8): seed(pid, cfg, cost=.0003)
    calls = []
    original = expense._source_for
    def inspect(*args):
        calls.append(1)
        return original(*args)
    monkeypatch.setattr(expense, '_source_for', inspect)
    assert expense.ledger(pid)['counts']['supported_estimate'] == 8
    assert len(calls) == 1
    record = db.one("SELECT * FROM expense_evidence WHERE project_id=? AND kind='tariff'", (pid,))
    security.safe_object(record['document_sha256']).write_bytes(b'tampered')
    assert expense.ledger(pid)['counts']['unsupported_cost'] == 8
    assert len(calls) == 2


def test_related_records_page_without_loading_calls_and_new_evidence_is_immediate(client, monkeypatch):
    pid = project(client); cfg = configured(monkeypatch, pid)
    for i in range(25): expense.append(pid, 'account_observation', {'index': i})
    monkeypatch.setattr(expense, 'ledger', lambda *args: pytest.fail('Evidence navigation must not build the call ledger'))
    page = client.get(f'/api/v1/projects/{pid}/expenses?view=evidence&limit=20').json()
    second = client.get(f'/api/v1/projects/{pid}/expenses?view=evidence&limit=20&offset=20').json()
    assert page['filtered_count'] == 25 and len(page['records']) == 20 and len(second['records']) == 5
    assert not {r['id'] for r in page['records']} & {r['id'] for r in second['records']}
    expense.append(pid, 'account_observation', {'index': 25})
    assert client.get(f'/api/v1/projects/{pid}/expenses?view=evidence&limit=20').json()['filtered_count'] == 26
    other = project(client)
    assert client.get(f'/api/v1/projects/{other}/expenses?view=evidence&limit=20').json()['records'] == []


def test_pricing_audit_is_loaded_once_and_checks_exact_membership(client, monkeypatch):
    pid = project(client); configured(monkeypatch, pid)
    db.audit(pid, 'autopilot_scoped_reference_pricing', {'evidence': {'captured_at': 'stamp'},
        'updated_completed_run_estimates': [{'id': 'r1', 'estimate': .2}, {'id': 'r1', 'estimate': .3}]})
    from app.query_observer import observe
    with observe() as stats, read.proof_scope():
        first = read.pricing_audits(pid, 'stamp')
        assert read.pricing_audits(pid, 'stamp') is first
        assert first[0][2] == {'r1': [.2, .3]}
    assert stats['counts']['reads'] == 1


def test_ledger_query_uses_project_order_index(client, monkeypatch):
    pid = project(client); cfg = configured(monkeypatch, pid); seed(pid, cfg)
    plan = db.rows('EXPLAIN QUERY PLAN SELECT g.id FROM generation_budget_usage g WHERE g.project_id=? ORDER BY g.created_at DESC,g.id', (pid,))
    text = ' '.join(str(r) for r in plan)
    assert 'expense_ledger_project_created' in text and 'TEMP B-TREE' not in text


def test_projection_cache_follows_updates_rollbacks_and_falls_back_if_trigger_missing(client, monkeypatch):
    pid = project(client); cfg = configured(monkeypatch, pid)
    rid = seed(pid, cfg, status='outcome_unknown')
    from app import expense_ledger_cache as cache
    assert cache.available()
    assert list(read.runs(pid))[0]['manifest']['provider']['currency'] == 'USD'
    with pytest.raises(RuntimeError):
        with db.transaction():
            db.execute('UPDATE generation_runs SET manifest=? WHERE id=?', (db.dumps({'provider': {**cfg, 'currency': 'CNY'}}), rid))
            assert list(read.runs(pid))[0]['manifest']['provider']['currency'] == 'CNY'
            raise RuntimeError('rollback')
    assert list(read.runs(pid))[0]['manifest']['provider']['currency'] == 'USD'
    db.execute('DROP TRIGGER expense_manifest_update_v1')
    db.execute('UPDATE generation_runs SET manifest=? WHERE id=?', (db.dumps({'provider': {**cfg, 'currency': 'CNY'}}), rid))
    assert not cache.available()
    assert list(read.runs(pid))[0]['manifest']['provider']['currency'] == 'CNY'
    with db.transaction() as connection:
        cache.manage(connection)
    assert cache.available()
    assert list(read.runs(pid))[0]['manifest']['provider']['currency'] == 'CNY'
