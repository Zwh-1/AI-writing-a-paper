import sys
import threading
import time
from pathlib import Path
import pytest
from test_workbench import client, project
from app import db, tasks
from app.mcp_integration import registry, catalog, executor, inputs, jobs
from test_integration import request, execute


def service(pid, tmp_path, mode='auto'):
    saved = registry.save_server(pid, {'name': '免费交互夹具', 'protocol_mode': mode, 'command': sys.executable,
        'args': ['-I', '-X', 'utf8', str(Path(__file__).with_name('fixture_server.py')), str(tmp_path/'effects.log')]})
    directory = catalog.refresh(pid, saved['id'])
    binding = registry.save_binding(pid, {'server_revision_id': saved['revision_id'], 'policy': {
        'allowed_operations': ['tool:legacy_label', 'tool:job_start', 'tool:job_status', 'tool:job_cancel'], 'timeout_seconds': 20,
        'job_contracts': {'job_start': {'status_operation': 'job_status', 'cancel_operation': 'job_cancel', 'result_field': 'result'}}}})
    return {'binding_id': binding['id'], 'catalog_id': directory['id']}


@pytest.mark.parametrize('action', ['accept', 'decline'])
def test_legacy_input_keeps_original_call_and_live_process(client, tmp_path, action):
    pid = project(client); installed = service(pid, tmp_path, 'legacy')
    call = executor.prepare(pid, request(pid, installed, 'legacy_label'))
    worker = threading.Thread(target=tasks.run_one, args=(call['task_id'],), daemon=True); worker.start()
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        current = executor.get(pid, call['id'])
        if current.get('legacy_inputs'): break
        if not worker.is_alive(): pytest.fail(str(current))
        time.sleep(.05)
    else: pytest.fail('legacy request not surfaced')
    pending = current['legacy_inputs'][0]
    answer = {'action': action, **({'content': {'label': 'free-label'}} if action == 'accept' else {})}
    assert inputs.submit(pid, call['id'], {'input_responses': {pending['id']: answer}})['id'] == call['id']
    worker.join(timeout=15); assert not worker.is_alive()
    final = executor.get(pid, call['id'])
    assert final['state'] == 'completed', final
    assert final['result']['structured_data']['action'] == action
    assert db.one('SELECT COUNT(*) n FROM mcp_call_attempts WHERE call_id=?', (call['id'],))['n'] == 1


def test_remote_job_status_does_not_resubmit_start(client, tmp_path):
    pid = project(client); installed = service(pid, tmp_path)
    call = execute(pid, request(pid, installed, 'job_start'))
    assert call['outcome'] == 'remote_pending', call
    job = db.one('SELECT id FROM mcp_jobs WHERE call_id=?', (call['id'],))
    control = jobs.action(pid, job['id'], 'status', 'poll-1')
    tasks.run_one(control['call']['task_id'])
    final = jobs.get(pid, job['id'])
    assert final['state'] == 'completed' and final['result']['result']['answer'] == 42
    assert jobs.action(pid, job['id'], 'status', 'poll-2')['call'] is None
    assert (tmp_path/'effects.log').read_bytes() == b'start\n'
    from app.mcp_integration import domains
    preview = domains.preview(pid, call['id'], 'note')
    receipt = domains.import_result(pid, preview)
    row = db.one('SELECT data FROM studio_records WHERE id=?', (receipt['objects'][0]['id'],))
    value = db.loads(row['data'])
    assert '42' in value['text'] and value['mcp_provenance']['final_job_receipt']['job_id'] == job['id']
    assert executor.get(pid, call['id'])['outcome'] == 'remote_pending'


def test_modern_wait_reuses_stdio_process_with_ephemeral_request_state_key(client, tmp_path):
    pid = project(client)
    saved = registry.save_server(pid, {'name': '进程临时签名密钥夹具', 'command': sys.executable,
        'args': ['-I', '-X', 'utf8', str(Path(__file__).with_name('fixture_server.py')), str(tmp_path/'effects.log'), 'ephemeral']})
    directory = catalog.refresh(pid, saved['id'])
    binding = registry.save_binding(pid, {'server_revision_id': saved['revision_id'], 'policy': {'allowed_operations': ['tool:process_id', 'tool:ask_label']}})
    installed = {'binding_id': binding['id'], 'catalog_id': directory['id']}
    first = execute(pid, request(pid, installed, 'process_id', key='before'))
    call = execute(pid, request(pid, installed, 'ask_label', key='ask'))
    assert call['state'] == 'awaiting_input'
    child = inputs.submit(pid, call['id'], {'input_responses': {'label': {'action': 'accept', 'content': {'label': 'same-process'}}}})
    tasks.run_one(child['task_id'])
    final = executor.get(pid, child['id'])
    assert final['outcome'] == 'succeeded', final
    last = execute(pid, request(pid, installed, 'process_id', key='after'))
    assert first['result']['structured_data']['pid'] == last['result']['structured_data']['pid']


def test_remote_cancel_requires_precise_approval_and_has_terminal_receipt(client, tmp_path):
    pid = project(client); installed = service(pid, tmp_path)
    binding = registry.binding(pid, installed['binding_id'])
    registry.save_binding(pid, {'expected_revision': binding['revision'], 'policy': {**binding['policy'], 'read_only': False, 'write_operations': ['tool:job_cancel']}}, binding['id'])
    call = execute(pid, request(pid, installed, 'job_start'))
    job = db.one('SELECT id FROM mcp_jobs WHERE call_id=?', (call['id'],))
    preview = jobs.cancel_intent(pid, job['id'], 'cancel-once')
    db.execute("UPDATE mcp_write_intents SET state='approved' WHERE id=?", (preview['intent']['id'],))
    control = jobs.action(pid, job['id'], 'cancel', 'cancel-once', preview['intent']['id'])
    tasks.run_one(control['call']['task_id'])
    assert jobs.get(pid, job['id'])['state'] == 'cancelled'
    assert jobs.action(pid, job['id'], 'cancel', 'again')['call'] is None
    assert (tmp_path/'effects.log').read_bytes() == b'start\n'


def test_legacy_cancel_does_not_replay_original_interaction(client, tmp_path):
    pid = project(client); installed = service(pid, tmp_path, 'legacy')
    call = executor.prepare(pid, request(pid, installed, 'legacy_label'))
    worker = threading.Thread(target=tasks.run_one, args=(call['task_id'],), daemon=True); worker.start()
    deadline = time.monotonic()+15
    while time.monotonic()<deadline:
        if executor.get(pid, call['id']).get('legacy_inputs'): break
        time.sleep(.05)
    else: pytest.fail('no legacy pending input')
    executor.cancel(pid, call['id']); worker.join(timeout=10)
    assert not worker.is_alive()
    final = executor.get(pid, call['id'])
    assert final['state'] in ('outcome_unknown', 'needs_review'), final
    assert db.one('SELECT COUNT(*) n FROM mcp_call_attempts WHERE call_id=?', (call['id'],))['n'] == 1
