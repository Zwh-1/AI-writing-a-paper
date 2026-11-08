import sys
from pathlib import Path
import time
import pytest
from fastapi import HTTPException
from test_workbench import client, project
from app import db, tasks
from app.mcp_integration import registry, catalog, executor, inputs, billing
from test_integration import install, request, execute


def fault_service(pid, tmp_path, timeout=10):
    server = registry.save_server(pid, {'name': '故障协议夹具', 'command': sys.executable,
        'args': ['-I', '-X', 'utf8', str(Path(__file__).with_name('fixture_server.py')), str(tmp_path / 'effects.log')]})
    directory = catalog.refresh(pid, server['id'])
    binding = registry.save_binding(pid, {'server_revision_id': server['revision_id'], 'policy': {'allowed_operations': ['tool:counted', 'tool:ask_label'], 'timeout_seconds': timeout}})
    return {'binding_id': binding['id'], 'catalog_id': directory['id']}


def expire(identity):
    db.execute("UPDATE tasks SET status='running',lease_until=?,attempt=attempt+1 WHERE id=?", (time.time() - 10, identity))
    tasks.recover()


def test_crash_after_durable_response_recovers_without_another_send(client, monkeypatch):
    pid = project(client); configured = install(client, pid)
    call = executor.prepare(pid, request(pid, configured))
    original = executor.commit_response
    class ProcessExit(BaseException): pass
    def crash(*args, **kwargs): raise ProcessExit()
    monkeypatch.setattr(executor, 'commit_response', crash)
    with pytest.raises(ProcessExit): tasks.run_one(call['task_id'])
    saved = executor.get(pid, call['id'])
    attempt = db.one('SELECT * FROM mcp_call_attempts WHERE call_id=?', (call['id'],))
    assert saved['state'] == 'response_received' and attempt['raw_blob']
    monkeypatch.setattr(executor, 'commit_response', original)
    expire(call['task_id']); tasks.run_one(call['task_id'])
    assert executor.get(pid, call['id'])['state'] == 'completed'
    assert db.one('SELECT COUNT(*) n FROM mcp_call_attempts WHERE call_id=?', (call['id'],))['n'] == 1
    assert db.one('SELECT COUNT(*) n FROM mcp_results WHERE call_id=?', (call['id'],))['n'] == 1


def test_effect_then_disconnect_stays_unknown_and_is_not_replayed(client, tmp_path):
    pid = project(client); configured = fault_service(pid, tmp_path)
    call = execute(pid, request(pid, configured, 'counted', {'crash': True}))
    assert call['state'] == 'outcome_unknown'
    assert db.one('SELECT status FROM tasks WHERE id=?', (call['task_id'],))['status'] == 'outcome_unknown'
    assert (tmp_path / 'effects.log').read_bytes() == b'effect\n'
    expire(call['task_id'])
    assert db.one('SELECT status FROM tasks WHERE id=?', (call['task_id'],))['status'] == 'outcome_unknown'
    assert not tasks.run_one(call['task_id'])
    assert billing.summary(pid)['unknown_calls'] == 1


def test_user_input_continues_exact_original_request_and_rejects_changed_answer(client, tmp_path):
    pid = project(client); configured = fault_service(pid, tmp_path)
    call = execute(pid, request(pid, configured, 'ask_label'))
    assert call['state'] == 'awaiting_input', call
    assert db.one('SELECT status FROM tasks WHERE id=?', (call['task_id'],))['status'] == 'incomplete'
    answer = {'input_responses': {'label': {'action': 'accept', 'content': {'label': '合成测试'}}}}
    child = inputs.submit(pid, call['id'], answer)
    assert child['parent_call_id'] == call['id'] and child['request']['arguments'] == call['request']['arguments']
    tasks.run_one(child['task_id'])
    complete = executor.get(pid, child['id'])
    assert complete['state'] == 'completed', complete
    assert complete['result']['structured_data']['content']['label'] == '合成测试'
    assert inputs.submit(pid, call['id'], answer)['id'] == child['id']
    with pytest.raises(HTTPException): inputs.submit(pid, call['id'], {'input_responses': {'label': {'action': 'cancel'}}})


def test_reserved_but_unsent_is_safe_to_resume(client):
    pid = project(client); configured = install(client, pid)
    call = executor.prepare(pid, request(pid, configured))
    db.execute("UPDATE mcp_calls SET state='reserved' WHERE id=?", (call['id'],))
    db.execute('INSERT INTO mcp_call_attempts(id,project_id,call_id,attempt_no,phase,started_at) VALUES(?,?,?,?,?,?)', (db.uid(), pid, call['id'], 1, 'prepared', db.now()))
    expire(call['task_id']); tasks.run_one(call['task_id'])
    assert executor.get(pid, call['id'])['state'] == 'completed'
    assert db.one('SELECT COUNT(*) n FROM mcp_call_attempts WHERE call_id=? AND sent_at IS NOT NULL', (call['id'],))['n'] == 1
