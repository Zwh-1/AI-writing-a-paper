"""Database contention is actionable without resending paid work."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_workbench import client, project, file
from test_paper_writing import manuscript
from test_paper_recovery import stopped
from app import db, security, paper_recovery, paper_writing
from app.database_errors import is_busy
from app.api.v2.middleware import ApiContractMiddleware
from app.writing_agent import evidence


@pytest.mark.parametrize('message', ['database is locked', 'database table is locked', 'database schema is locked', 'database is busy'])
def test_busy_stop_reason_is_readable_and_keeps_original(message):
    reason = paper_recovery.stop_reason(message)
    assert reason['code'] == 'DATABASE_BUSY'
    assert '数据库写入繁忙' in reason['message']
    assert '重新检查' in reason['suggestion']
    assert reason['raw'] == message
    assert is_busy(sqlite3.OperationalError(message))


def test_other_operational_errors_are_not_labelled_busy():
    assert not is_busy(sqlite3.OperationalError('no such table: missing'))
    assert not is_busy(ValueError('database is locked'))
    reason = paper_recovery.stop_reason('{"code":"SOURCE_ACCESS_REVOKED","message":"来源仅限本地"}')
    assert reason['code'] == 'SOURCE_ACCESS_REVOKED' and reason['message'] == '来源仅限本地'


@pytest.mark.parametrize('method', ['GET', 'POST'])
def test_v2_reports_busy_with_request_id_and_preserves_mutation_uncertainty(method):
    app = FastAPI()
    @app.api_route('/failure', methods=['GET', 'POST'])
    def failure():
        raise sqlite3.OperationalError('database is locked')
    registry = SimpleNamespace(service='workbench', resolve=lambda path, method: (None, '/failure'))
    app.add_middleware(ApiContractMiddleware, registry=registry)
    with TestClient(app) as c:
        response = c.request(method, '/api/v2/failure', headers={'X-Request-Id': 'req_busy_fixture'})
    assert response.status_code == 503
    value = response.json()
    assert value['error']['code'] == 'DATABASE_BUSY'
    assert '数据库写入繁忙' in value['error']['message']
    assert value['meta']['request_id'] == response.headers['X-Request-Id'] == 'req_busy_fixture'
    assert value['error']['unknown_outcome'] is (method == 'POST')
    assert value['error']['retriable'] is (method == 'GET')
    assert response.headers['Retry-After'] == '2'


def test_recovery_busy_is_incomplete_and_never_queues_work(manuscript, monkeypatch):
    tid, _ = stopped(manuscript)
    before = db.one('SELECT * FROM tasks WHERE id=?', (tid,))
    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError('database is locked')
    monkeypatch.setattr(paper_writing, 'validate_request', unavailable)
    value = paper_recovery.status(manuscript['pid'], tid)
    assert value['check_status'] == 'unavailable' and not value['can_resume']
    assert value['blockers'][0]['code'] == 'DATABASE_BUSY'
    assert value['model_requests_sent'] == 0 and not value['task_queued']
    assert db.one('SELECT * FROM tasks WHERE id=?', (tid,)) == before
    assert not db.rows('SELECT * FROM generation_runs')


@pytest.mark.parametrize('origin', ['fact', 'artifact', 'source'])
def test_unchanged_evidence_can_be_read_while_another_connection_owns_writer(client, origin):
    pid = project(client)
    if origin == 'fact':
        identity = client.post(f'/api/v1/projects/{pid}/facts', json={'label':'测试事实', 'statement':'仅限合成验证。'}).json()['id']
        sync = evidence.sync_fact
    elif origin == 'artifact':
        identity = db.uid()
        sha = security.put_blob(b'synthetic result')
        db.execute('INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)',
            (identity, pid, '测试产物', 'test_run', sha, db.dumps({'egress':'selected_content'}), db.now()))
        sync = evidence.sync_artifact
    else:
        original = file(client, pid, '用于验证重复读取不申请数据库写锁。')
        identity = db.one('SELECT id FROM sources WHERE file_id=?', (original['id'],))['id']
        sync = evidence.sync_source
    first = sync(pid, identity)
    connection = db.connect()
    try:
        connection.execute('BEGIN IMMEDIATE')
        again = sync(pid, identity)
    finally:
        connection.rollback()
        connection.close()
    assert again['id'] == first['id'] and again['version_current']
    assert db.one('SELECT COUNT(*) n FROM evidence_items WHERE project_id=?', (pid,))['n'] == 1


def test_changed_fact_creates_new_version_and_parallel_first_sync_is_unique(client):
    pid = project(client)
    fid = client.post(f'/api/v1/projects/{pid}/facts', json={'label':'事实', 'statement':'初始说明。'}).json()['id']
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: evidence.sync_fact(pid, fid), range(2)))
    assert results[0]['id'] == results[1]['id']
    db.execute('UPDATE facts SET revision=revision+1 WHERE id=?', (fid,))
    revised = evidence.sync_fact(pid, fid)
    assert revised['id'] != results[0]['id']
    assert db.one('SELECT validity FROM evidence_items WHERE id=?', (results[0]['id'],))['validity'] == 'historical'
    assert db.one('SELECT COUNT(*) n FROM evidence_items WHERE project_id=?', (pid,))['n'] == 2
