"""Batch permission checks stay live, bounded and isolated across threads."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
import sqlite3
import pytest
from test_workbench import client, project
from test_writing_agent import env
from test_derived_revision_permissions import replaced, body
from app import db, read_validation, knowledge_service, paper_recovery
from app.writing_agent.provenance import revision_permissions


def test_batch_reuses_only_identical_read_checks_and_expires_at_scope_exit(client):
    calls = []
    def load(): calls.append(1); return len(calls)
    with read_validation.scope():
        assert read_validation.checked('x', load) == read_validation.checked('x', load) == 1
    with read_validation.scope():
        assert read_validation.checked('x', load) == 2
    assert read_validation.checked('x', load) == 3


@pytest.mark.parametrize('write', ['separate_connection', 'active_transaction', 'raw_connection'])
def test_live_writes_invalidate_batch_results(client, write):
    db.set_setting('test_access', True)
    def value(): return db.setting('test_access')
    with read_validation.scope():
        assert read_validation.checked('access', value) is True
        if write == 'active_transaction':
            with db.transaction():
                assert read_validation.checked('access', value) is True
                db.set_setting('test_access', False)
                assert read_validation.checked('access', value) is False
        elif write == 'raw_connection':
            connection = db._read_connection()
            connection.execute('UPDATE settings SET value=? WHERE key=?', ('false','test_access'))
            connection.commit()
        else:
            db.set_setting('test_access', False)
        assert read_validation.checked('access', value) is False


def test_other_connection_commit_is_seen_immediately_inside_batch(client):
    db.set_setting('test_access', True)
    with read_validation.scope():
        assert read_validation.checked('access', lambda: db.setting('test_access')) is True
        with sqlite3.connect(db.DB_PATH) as connection:
            connection.execute('UPDATE settings SET value=? WHERE key=?', ('false','test_access'))
        assert read_validation.checked('access', lambda: db.setting('test_access')) is False


def test_copied_context_never_reuses_parent_thread_cache(client):
    with read_validation.scope():
        assert read_validation.checked('same', lambda: 'parent') == 'parent'
        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(copy_context().run, lambda: read_validation.checked('same', lambda: 'child')).result(timeout=2)
    assert result == 'child'


def test_batches_do_not_cache_exceptions(client):
    with read_validation.scope():
        with pytest.raises(ValueError):
            read_validation.checked('failure', lambda: (_ for _ in ()).throw(ValueError('bad')))
        assert read_validation.checked('failure', lambda: 'fixed') == 'fixed'


def test_historical_access_rechecks_revocation_within_same_batch(env, monkeypatch):
    from fastapi import HTTPException
    item, replacement, fid = replaced(env)
    rid = body(env, [item['id']])
    with read_validation.scope():
        assert revision_permissions(env['pid'], rid)
        db.execute("UPDATE files SET egress='local_only' WHERE id=?", (fid,))
        with pytest.raises(HTTPException):
            revision_permissions(env['pid'], rid)


def test_source_exclusion_batch_reuses_checks_and_observes_live_policy(env, monkeypatch):
    item, replacement, fid = replaced(env)
    sid = item['origin_id']
    original = knowledge_service._source_is_excluded
    calls = []
    def load(*args, **kwargs): calls.append(1); return original(*args, **kwargs)
    monkeypatch.setattr(knowledge_service, '_source_is_excluded', load)
    with read_validation.scope():
        assert knowledge_service.source_is_excluded(env['pid'], sid)
        assert knowledge_service.source_is_excluded(env['pid'], sid)
        assert len(calls) == 1
        db.set_setting('document_observation_supersessions', {})
        assert not knowledge_service.source_is_excluded(env['pid'], sid)
        assert len(calls) == 2


def test_recovery_sources_share_checks_but_not_subsequent_invocations(env, monkeypatch):
    item, replacement, fid = replaced(env)
    rid = body(env, [item['id']])
    task = {'project_id': env['pid'], 'payload': db.dumps({'snapshot': {'sections': [
        {'id':'one','current_revision_id':rid}, {'id':'two','current_revision_id':rid}]}})}
    checks=[]; original = knowledge_service._source_is_excluded
    def counted(*args, **kwargs): checks.append(args); return original(*args, **kwargs)
    monkeypatch.setattr(knowledge_service, '_source_is_excluded', counted)
    assert len(paper_recovery.validate_sources(task)) == 2
    count = len(checks)
    assert count > 0
    assert len(paper_recovery.validate_sources(task)) == 2
    assert len(checks) == count * 2


def test_source_permission_query_does_not_load_full_layout_observations(env, monkeypatch):
    item, replacement, fid = replaced(env)
    db.set_setting('document_observation_supersessions', {})
    seen = []; original = db.rows
    def rows(sql, args=()):
        seen.append(sql)
        return original(sql, args)
    monkeypatch.setattr(db,'rows',rows)
    assert not knowledge_service.source_is_excluded(env['pid'], item['origin_id'])
    assert not any('SELECT s.*' in sql or 'SELECT u.*' in sql for sql in seen)


def test_recovery_lane_remains_available_with_saturated_business_pool(monkeypatch):
    import asyncio
    import threading
    import httpx
    from fastapi import FastAPI
    from app import http_io
    app = FastAPI()
    entered = threading.Event(); release = threading.Event()
    lock = threading.Lock(); count = 0
    @app.get('/api/v1/heavy')
    def heavy():
        nonlocal count
        with lock:
            count += 1
            if count == http_io.CAPACITIES['business']: entered.set()
        release.wait(4)
        return {'finished':True}
    @app.get('/api/v1/projects/{pid}/paper-writing/{tid}/resume-preflight')
    def recovery(pid: str, tid: str):
        return {'can_resume':True, 'task_id':tid}
    http_io.install(app)
    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as peer:
            pending = [asyncio.create_task(peer.get('/api/v1/heavy')) for _ in range(http_io.CAPACITIES['business'])]
            try:
                while not entered.is_set(): await asyncio.sleep(.01)
                value = await asyncio.wait_for(peer.get('/api/v1/projects/p/paper-writing/t/resume-preflight'), timeout=1)
                assert value.status_code == 200 and value.json()['can_resume']
                assert not release.is_set()
            finally:
                release.set()
                await asyncio.gather(*pending)
    asyncio.run(exercise())
