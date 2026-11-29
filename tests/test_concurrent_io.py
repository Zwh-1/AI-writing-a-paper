"""Contention regressions: progress, cancellation and shutdown must keep moving."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from contextvars import copy_context
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from test_workbench import client, project
from app import db, main, security, tasks
from app.mcp_integration import client as transport, connections


def test_copied_read_session_uses_worker_connection(client):
    db.set_setting('thread-fixture', 'parent')
    with db.read_session():
        parent = db._READ_SESSION.get()[1]
        def work():
            with db.read_session():
                assert db._READ_SESSION.get()[1] is not parent
                assert db.setting('thread-fixture') == 'parent'
                db.set_setting('thread-fixture', 'worker')
            return db.setting('thread-fixture')
        with ThreadPoolExecutor(1) as pool:
            assert pool.submit(copy_context().run, work).result(timeout=2) == 'worker'
        assert db.setting('thread-fixture') == 'worker'


@pytest.mark.parametrize('operation', [lambda: db.one('SELECT 1'), lambda: db.set_setting('x', 1),
                                      lambda: _nested_transaction()])
def test_copied_transaction_fails_without_waiting_on_parent(client, operation):
    with db.transaction(), ThreadPoolExecutor(1) as pool:
        with pytest.raises(RuntimeError, match='transaction|事务'):
            pool.submit(copy_context().run, operation).result(timeout=1)


def _nested_transaction():
    with db.transaction():
        pass


@pytest.mark.parametrize('version', ['v1', 'v2'])
def test_http_saturated_business_pool_preserves_status_and_cancel(client, monkeypatch, version):
    # Exercise sixteen storage workers; identical-read coalescing has its own checks.
    monkeypatch.setenv('PAPER_READ_CACHE','0')
    pid = project(client)
    task = tasks.enqueue(pid, 'parse', {})
    entered = 0
    lock = threading.Lock()
    release = threading.Event()
    def blocked(*args, **kwargs):
        nonlocal entered
        with lock:
            entered += 1
        release.wait(4)
        return []
    # Exercise the registered route, preserving its original sync function.
    original = main.db.rows
    def rows(sql, *args, **kwargs):
        if sql.startswith('SELECT * FROM projects ORDER BY') or sql.startswith('SELECT * FROM projects WHERE archived=0 ORDER BY'):
            return blocked()
        return original(sql, *args, **kwargs)
    monkeypatch.setattr(main.db, 'rows', rows)
    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://testserver',
                cookies={'paper_session': security.SESSION_TOKEN}, headers={'X-CSRF-Token': security.SESSION_TOKEN}) as peer:
            prefix = '/api/' + version
            pending = [asyncio.create_task(peer.get(prefix + '/projects')) for _ in range(48)]
            try:
                deadline = time.monotonic() + 2
                while entered < 16 and time.monotonic() < deadline:
                    await asyncio.sleep(.01)
                assert entered >= 16
                assert entered <= 16, 'business handlers exceeded their bounded execution lane'
                health = prefix + ('/system/health' if version == 'v2' else '/health')
                assert (await asyncio.wait_for(peer.get(health), .8)).status_code == 200
                response = await asyncio.wait_for(peer.get(prefix + '/tasks/' + task['id']), .8)
                assert response.status_code == 200
                response = await asyncio.wait_for(peer.post(prefix + '/tasks/' + task['id'] + '/cancel'), .8)
                assert (response.json()['data']['task'] if version == 'v2' else response.json())['status'] == 'cancelled'
                assert not release.is_set()
            finally:
                release.set()
                await asyncio.gather(*pending)
    asyncio.run(exercise())


@pytest.fixture
def mcp_loop():
    connections.shutdown()
    yield
    connections.shutdown()


ENTRY = {'kind': 'tool', 'name': 'fixture', 'schema_hash': 'schema', 'output_schema': None}


def fake_transport(monkeypatch):
    class Result:
        def model_dump(self, **kwargs): return {'ok': True}
    async def call(*args, **kwargs): return Result()
    session = SimpleNamespace(session=SimpleNamespace(call_tool=call))
    @asynccontextmanager
    async def connection(*args, **kwargs): yield session
    async def discover(*args): return {'entries': [ENTRY], 'protocol_version': 'fixture'}
    monkeypatch.setattr(transport, 'connection', connection)
    monkeypatch.setattr(transport, 'discover_connected', discover)


def invoke(before=lambda: None, cancelled=lambda: False, timeout=2):
    return transport.invoke('p', {}, 's', ENTRY, {}, timeout, before, cancelled)


def test_blocked_before_send_keeps_other_mcp_calls_moving(mcp_loop, monkeypatch):
    fake_transport(monkeypatch)
    entered = threading.Event(); release = threading.Event()
    def before(): entered.set(); release.wait(3)
    with ThreadPoolExecutor(2) as pool:
        pending = pool.submit(transport.sync, invoke(before))
        try:
            assert entered.wait(1)
            other = pool.submit(transport.sync, invoke())
            assert other.result(timeout=.8)[0] == {'ok': True}
        finally:
            release.set()
        assert pending.result(timeout=2)[0] == {'ok': True}


def test_invocation_timeout_includes_session_wait(mcp_loop, monkeypatch):
    fake_transport(monkeypatch)
    @asynccontextmanager
    async def blocked(*args, **kwargs):
        await asyncio.sleep(.4)
        pytest.fail('deadline did not cover acquiring a connection')
        yield
    monkeypatch.setattr(transport, 'connection', blocked)
    with pytest.raises(TimeoutError):
        transport.sync(invoke(timeout=.05))


def test_deadline_during_ledger_write_waits_for_commit_without_sending(mcp_loop, monkeypatch):
    fake_transport(monkeypatch)
    committed = threading.Event(); sent = []
    class Session:
        async def call_tool(self, *args, **kwargs): sent.append(True)
    @asynccontextmanager
    async def connection(*args, **kwargs): yield SimpleNamespace(session=Session())
    monkeypatch.setattr(transport, 'connection', connection)
    def before():
        time.sleep(.12)
        committed.set()
    with pytest.raises(TimeoutError):
        transport.sync(invoke(before, timeout=.05))
    assert committed.is_set()
    assert not sent


def test_slow_oauth_vault_does_not_block_shared_loop(mcp_loop, monkeypatch):
    from app.mcp_integration.auth import Storage
    entered = threading.Event(); release = threading.Event()
    def read():
        entered.set(); release.wait(2)
        return {}
    storage = Storage('fixture')
    monkeypatch.setattr(storage, 'read', read)
    with ThreadPoolExecutor(2) as pool:
        pending = pool.submit(connections.sync, storage.get_tokens())
        try:
            assert entered.wait(1)
            assert pool.submit(connections.sync, asyncio.sleep(0, result='responsive')).result(timeout=.5) == 'responsive'
        finally:
            release.set()
        assert pending.result(timeout=1) is None


def test_cancelled_waiter_does_not_close_active_session(mcp_loop, monkeypatch):
    fake_transport(monkeypatch)
    async def exercise():
        closed = asyncio.Event(); holding = asyncio.Event(); release = asyncio.Event()
        @asynccontextmanager
        async def opener():
            try: yield object()
            finally: closed.set()
        async def owner():
            async with connections.pooled('shared', opener):
                holding.set(); await release.wait()
        @asynccontextmanager
        async def waiting(*args, **kwargs):
            async with connections.pooled('shared', opener) as value: yield value
        monkeypatch.setattr(transport, 'connection', waiting)
        active = asyncio.create_task(owner())
        await holding.wait()
        try:
            with pytest.raises(InterruptedError):
                await asyncio.wait_for(invoke(cancelled=lambda: True), .5)
            assert not closed.is_set()
        finally:
            release.set(); await active
            await connections.close_all()
    transport.sync(exercise())


def test_concurrent_pool_eviction_respects_capacity(mcp_loop, monkeypatch):
    monkeypatch.setattr(connections, 'MAX_SESSIONS', 1)
    async def exercise():
        live = 0; peak = 0
        @asynccontextmanager
        async def opener():
            nonlocal live, peak
            live += 1; peak = max(peak, live)
            try: yield object()
            finally:
                await asyncio.sleep(.04)
                live -= 1
        async with connections.pooled('old', opener): pass
        async def use(key):
            try:
                async with connections.pooled(key, opener): await asyncio.sleep(.05)
            except Exception as error:
                assert 'CONNECTION_LIMIT' in str(error)
        try:
            await asyncio.gather(*(use(str(i)) for i in range(6)))
            assert peak <= 1
            assert len(connections._sessions) <= 1
        finally:
            await connections.close_all()
        assert live == 0
    transport.sync(exercise())


def test_mcp_sync_reentrancy_is_rejected(mcp_loop):
    async def exercise():
        with pytest.raises(RuntimeError, match='loop|事件循环'):
            connections.sync(asyncio.sleep(0))
    # A broken implementation would deadlock; test in a daemon to bound the failure.
    finished = threading.Event(); failures = []
    def run():
        try: connections.sync(exercise())
        except BaseException as error: failures.append(error)
        finally: finished.set()
    threading.Thread(target=run, daemon=True).start()
    assert finished.wait(1), 'reentrant sync deadlocked the MCP event loop'
    if failures: raise failures[0]


def test_mcp_shutdown_joins_thread_and_can_restart(mcp_loop):
    for _ in range(3):
        assert connections.sync(asyncio.sleep(0, result='alive')) == 'alive'
        thread = connections._thread; loop = connections._loop
        connections.shutdown()
        assert not thread.is_alive()
        assert loop.is_closed()
        assert connections._loop is None


def test_shutdown_waits_for_ledger_commit_before_closing_loop(mcp_loop, monkeypatch):
    fake_transport(monkeypatch)
    entered = threading.Event(); release = threading.Event(); committed = threading.Event()
    def before():
        entered.set(); release.wait(2); committed.set()
    with ThreadPoolExecutor(3) as pool:
        pending = pool.submit(connections.sync, invoke(before))
        assert entered.wait(1)
        closing = pool.submit(connections.shutdown)
        try:
            time.sleep(.1)
            assert not pending.done(), 'shutdown abandoned an active ledger write'
            assert not closing.done()
            with pytest.raises(RuntimeError, match='shutting down'):
                pool.submit(connections.sync, asyncio.sleep(0)).result(timeout=.5)
        finally:
            release.set()
        with pytest.raises(InterruptedError): pending.result(timeout=2)
        closing.result(timeout=2)
        assert committed.is_set()
        assert connections._loop is None


def test_mcp_dispatch_rejects_active_transaction(client, mcp_loop):
    with db.transaction(), pytest.raises(RuntimeError, match='transaction|事务'):
        connections.sync(asyncio.sleep(0))
