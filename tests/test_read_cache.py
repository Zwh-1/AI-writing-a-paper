"""Cache correctness: external commits, rollback, isolation, concurrency and outage."""
import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.responses import JSONResponse
from app import db
from app.read_cache import ReadCache


@pytest.fixture
def local_cache(tmp_path, monkeypatch):
    database = tmp_path / 'read.sqlite3'
    with sqlite3.connect(database) as connection:
        connection.execute('CREATE TABLE sample(value INTEGER)')
        connection.execute('INSERT INTO sample VALUES(1)')
    monkeypatch.setattr(db, 'DB_PATH', database)
    monkeypatch.delenv('PAPER_REDIS_URL', raising=False)
    monkeypatch.delenv('PAPER_READ_CACHE', raising=False)
    cache = ReadCache()
    monkeypatch.setattr(cache, '_client', lambda: None)
    yield cache
    cache.close()


def read(cache, loader=None, **values):
    return cache.response('/api/v1/projects/{pid}', {'pid': 'p', **values},
        loader or (lambda: JSONResponse(db.one('SELECT value FROM sample'))))


def test_memory_hit_performs_no_business_queries(local_cache):
    from app.query_observer import observe
    assert read(local_cache).headers['X-Read-Cache'] == 'miss'
    with observe() as observed:
        reply = read(local_cache)
    assert json.loads(reply.body) == {'value': 1}
    assert reply.headers['X-Read-Cache'] == 'memory'
    assert observed['counts'] == {}


def test_external_commit_invalidates_both_tiers(local_cache):
    read(local_cache)
    with sqlite3.connect(db.DB_PATH) as external:
        external.execute('UPDATE sample SET value=2')
    reply = read(local_cache)
    assert reply.headers['X-Read-Cache'] == 'miss'
    assert json.loads(reply.body)['value'] == 2


def test_rollback_keeps_cache_and_transaction_bypasses_it(local_cache):
    read(local_cache)
    with pytest.raises(RuntimeError):
        with db.transaction():
            db.execute('UPDATE sample SET value=3')
            assert json.loads(read(local_cache).body)['value'] == 3
            raise RuntimeError('rollback')
    assert read(local_cache).headers['X-Read-Cache'] == 'memory'
    assert json.loads(read(local_cache).body)['value'] == 1


def test_commit_during_load_is_not_saved(local_cache):
    def loader():
        result = db.one('SELECT value FROM sample')
        db.execute('UPDATE sample SET value=2')
        return JSONResponse(result)
    assert json.loads(read(local_cache, loader).body)['value'] == 1
    assert json.loads(read(local_cache).body)['value'] == 2
    assert local_cache.counters['memory_hits'] == 0


def test_parallel_misses_share_one_loader(local_cache):
    started = threading.Event()
    release = threading.Event()
    calls = []
    def loader():
        calls.append(1)
        started.set()
        assert release.wait(3)
        return JSONResponse({'ok': True})
    with ThreadPoolExecutor(max_workers=6) as pool:
        jobs = [pool.submit(read, local_cache, loader) for _ in range(6)]
        assert started.wait(3)
        release.set()
        assert all(json.loads(job.result().body) == {'ok': True} for job in jobs)
    assert len(calls) == 1


def test_project_arguments_never_share_cache(local_cache):
    read(local_cache)
    reply = local_cache.response('/api/v1/projects/{pid}', {'pid': 'other'}, lambda: JSONResponse({'other': True}))
    assert reply.headers['X-Read-Cache'] == 'miss'
    assert json.loads(reply.body) == {'other': True}


def test_database_replacement_never_reuses_old_results(local_cache, tmp_path, monkeypatch):
    read(local_cache)
    other = tmp_path / 'other.sqlite3'
    with sqlite3.connect(other) as connection:
        connection.execute('CREATE TABLE sample(value INTEGER)')
        connection.execute('INSERT INTO sample VALUES(9)')
    monkeypatch.setattr(db, 'DB_PATH', other)
    assert json.loads(read(local_cache).body)['value'] == 9


def test_non_whitelisted_and_non_200_responses_not_cached(local_cache):
    calls = []
    def loader():
        calls.append(1)
        return JSONResponse({'error': True}, status_code=404)
    for _ in range(2):
        assert read(local_cache, loader).status_code == 404
        local_cache.response('/api/v1/tasks', {}, loader)
    assert len(calls) == 4
    assert local_cache.status()['entries'] == 0


def test_redis_roundtrip_and_outage_are_optional(local_cache, monkeypatch):
    class Redis:
        def __init__(self): self.items = {}; self.fail = False
        def get(self, key):
            if self.fail: raise ConnectionError('unavailable')
            return self.items.get(key)
        def setex(self, key, ttl, value): self.items[key] = value
    redis = Redis()
    monkeypatch.setattr(local_cache, '_client', lambda: redis)
    read(local_cache)
    local_cache.entries.clear(); local_cache.bytes = 0
    assert read(local_cache).headers['X-Read-Cache'] == 'redis'
    local_cache.entries.clear(); local_cache.bytes = 0; redis.fail = True
    assert json.loads(read(local_cache).body)['value'] == 1
    assert local_cache.counters['redis_errors'] == 1


def test_expiration_reloads(local_cache, monkeypatch):
    import app.read_cache as module
    monkeypatch.setattr(module, 'TTL', .01)
    read(local_cache)
    time.sleep(.02)
    assert read(local_cache).headers['X-Read-Cache'] == 'miss'


def test_headers_and_background_side_effects_not_cached(local_cache):
    from starlette.background import BackgroundTask
    for _ in range(2):
        result = read(local_cache, lambda: JSONResponse({'ok': True}, headers={'Set-Cookie': 'x=y'}, background=BackgroundTask(lambda: None)))
        assert 'X-Read-Cache' not in result.headers
    assert local_cache.status()['entries'] == 0
