import threading
import time
import pytest
from fastapi import HTTPException
from test_workbench import client, project, file
from test_integration import install, request, execute
from test_recovery import fault_service
from app import db, tasks, budget_usage
from app.mcp_integration import registry, executor, billing, domains


def priced(pid, installed):
    db.set_setting('mcp_free_only:' + pid, False)  # Synthetic receipts only; no paid provider is contacted.
    binding = registry.binding(pid, installed['binding_id'])
    return registry.save_binding(pid, {'expected_revision': binding['revision'], 'policy': {**binding['policy'],
        'currency': 'CNY', 'price_per_call': '0.5', 'max_cost': '1', 'pricing_ref': 'synthetic-price-not-paid'}}, binding['id'])


def test_budget_reservations_invoice_idempotency_and_unknown_effect_remain_distinct(client):
    pid = project(client); db.set_setting('expense_currency:' + pid, 'CNY')
    configured = install(client, pid); priced(pid, configured)
    first = execute(pid, request(pid, configured, key='cost-1'))
    second = execute(pid, request(pid, configured, key='cost-2'))
    blocked = execute(pid, request(pid, configured, key='cost-3'))
    assert first['state'] == second['state'] == 'completed' and blocked['state'] == 'budget_blocked'
    assert len(db.rows('SELECT * FROM mcp_call_attempts')) == 2
    assert budget_usage.charge(pid) == 1
    reservation = db.one("SELECT * FROM mcp_cost_entries WHERE call_id=?", (first['id'],))
    body = {'amount': '0.25', 'currency': 'CNY', 'receipt_id': 'synthetic-invoice-1', 'evidence': {'source': 'synthetic fixture'}, 'expected_reservation_id': reservation['id']}
    saved = billing.settle(pid, first['id'], body)
    assert billing.settle(pid, first['id'], body)['id'] == saved['id']
    assert budget_usage.charge(pid) == .75
    assert budget_usage.charge(pid, task_id=first['task_id']) == .25
    assert budget_usage.charge(pid, manifest_scope={'writing_session_id': 'unrelated'}) == 0
    with pytest.raises(HTTPException): billing.settle(pid, first['id'], {**body, 'amount': '0.3'})
    with pytest.raises(HTTPException): billing.settle(pid, second['id'], {**body, 'expected_reservation_id': db.one('SELECT id FROM mcp_cost_entries WHERE call_id=?', (second['id'],))['id']})
    db.execute("UPDATE mcp_calls SET state='outcome_unknown' WHERE id=?", (first['id'],))
    assert executor.get(pid, first['id'])['state'] == 'outcome_unknown'


def test_write_intent_is_single_logical_call_and_cannot_authorize_changed_arguments(client):
    pid = project(client); configured = install(client, pid)
    binding = registry.binding(pid, configured['binding_id'])
    registry.save_binding(pid, {'expected_revision': binding['revision'], 'policy': {**binding['policy'], 'read_only': False, 'write_operations': ['tool:project_overview']}}, binding['id'])
    body = request(pid, configured)
    with pytest.raises(HTTPException): executor.prepare(pid, body)
    intent = executor.intent(pid, body)
    response = client.post(f"/api/v1/projects/{pid}/integrations/mcp/write-intents/{intent['id']}/decision", json={'decision': 'approve'})
    assert response.status_code == 200
    call = executor.prepare(pid, {**body, 'intent_id': intent['id']})
    assert executor.prepare(pid, {**body, 'intent_id': intent['id']})['id'] == call['id']
    with pytest.raises(HTTPException) as error: executor.prepare(pid, {**body, 'intent_id': intent['id'], 'idempotency_key': 'another-write'})
    assert error.value.detail['code'] == 'INTENT_ALREADY_USED'


def test_resource_template_reads_real_source_and_import_is_idempotent_and_revocable(client):
    pid = project(client); original = file(client, pid, '合成资源模板原文。'); configured = install(client, pid)
    source = db.one('SELECT id FROM sources WHERE file_id=?', (original['id'],))
    body = {**request(pid, configured), 'operation': {'kind': 'resource_template', 'name': 'yantai://project/sources/{source_id}'}, 'arguments': {'source_id': source['id']}}
    call = execute(pid, body)
    assert call['outcome'] == 'succeeded'
    plan = domains.preview(pid, call['id'], 'note')
    receipt = domains.import_result(pid, plan)
    assert domains.import_result(pid, plan) == receipt
    assert len(receipt['objects']) == 1
    with pytest.raises(HTTPException): executor.prepare(pid, {**body, 'arguments': {'source_id': '../other'}, 'idempotency_key': 'invalid-resource'})
    db.execute("UPDATE files SET egress='local_only' WHERE id=?", (original['id'],))
    with pytest.raises(HTTPException): domains.import_result(pid, plan)


def test_cancel_before_send_has_no_effect_and_after_send_retains_unknown(client, tmp_path):
    pid = project(client); configured = fault_service(pid, tmp_path)
    body = request(pid, configured, 'counted', {'delay': 10})
    unsent = executor.prepare(pid, body)
    assert executor.cancel(pid, unsent['id'])['state'] == 'cancelled_before_send'
    tasks.run_one(unsent['task_id']); assert not (tmp_path / 'effects.log').exists()
    sent = executor.prepare(pid, {**body, 'idempotency_key': 'sent-cancel'})
    worker = threading.Thread(target=tasks.run_one, args=(sent['task_id'],), daemon=True); worker.start()
    deadline = time.monotonic() + 15
    while not (tmp_path / 'effects.log').exists() and time.monotonic() < deadline: time.sleep(.05)
    assert (tmp_path / 'effects.log').exists()
    executor.cancel(pid, sent['id']); worker.join(timeout=15); assert not worker.is_alive()
    assert executor.get(pid, sent['id'])['state'] == 'outcome_unknown'
    assert (tmp_path / 'effects.log').read_bytes() == b'effect\n'
    assert billing.summary(pid)['unknown_calls'] == 1


def test_concurrent_reservations_cannot_exceed_binding_budget(client):
    pid = project(client); db.set_setting('expense_currency:' + pid, 'CNY')
    configured = install(client, pid); binding = priced(pid, configured)
    registry.save_binding(pid, {'expected_revision': binding['revision'], 'policy': {**binding['policy'], 'max_cost': '0.5'}}, binding['id'])
    calls = [executor.prepare(pid, request(pid, configured, key='concurrent:' + str(i))) for i in range(2)]
    workers = [threading.Thread(target=tasks.run_one, args=(call['task_id'],), daemon=True) for call in calls]
    for worker in workers: worker.start()
    for worker in workers: worker.join(timeout=20); assert not worker.is_alive()
    states = [executor.get(pid, call['id'])['state'] for call in calls]
    assert sorted(states) == ['budget_blocked', 'completed']
    assert billing.charge(pid) == .5 and len(db.rows('SELECT * FROM mcp_call_attempts')) == 1


def test_currency_conflict_blocks_before_send_and_preserves_reason(client):
    pid = project(client); db.set_setting('expense_currency:' + pid, 'USD')
    configured = install(client, pid); priced(pid, configured)
    row = execute(pid, request(pid, configured))
    assert row['state'] == 'budget_blocked' and row['error_code'] == 'CURRENCY_CONFLICT'
    assert not db.rows('SELECT * FROM mcp_call_attempts')
