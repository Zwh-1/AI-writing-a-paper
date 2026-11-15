"""Repeated real SDK sessions under SQLite contention and long-call cancellation."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import threading
import time

import pytest

from test_workbench import client, project
from app import db
from app.mcp_integration import client as transport, connections, registry, stdio_transport


def test_repeated_real_sessions_storage_contention_and_cancellation(client, tmp_path, monkeypatch):
    connections.shutdown()
    monkeypatch.setattr(connections, 'MAX_SESSIONS', 3)
    created = []
    original = stdio_transport.sdk._create_platform_compatible_process
    async def spawn(*args, **kwargs):
        process = await original(*args, **kwargs)
        created.append(process)
        return process
    monkeypatch.setattr(stdio_transport.sdk, '_create_platform_compatible_process', spawn)
    pid = project(client)
    builtins = [registry.save_server(pid, {'name': '并发读取' + str(i), 'builtin': True}) for i in range(2)]
    counter = tmp_path / 'concurrent-effects.log'
    slow = registry.save_server(pid, {'name': '可取消长调用', 'command': sys.executable,
        'args': ['-I', '-X', 'utf8', str(Path(__file__).with_name('fixture_server.py')), str(counter)]})
    async def discover(server):
        return await transport.discover(pid, server['config'], server['id'])
    def call(server, entry, arguments, before=lambda: None, cancelled=lambda: False, timeout=10):
        return transport.sync(transport.invoke(pid, server['config'], server['id'], entry, arguments, timeout, before, cancelled))
    try:
        for cycle in range(3):
            catalogs = connections.sync(_gather(*(discover(server) for server in [*builtins, slow])))
            entries = [next(e for e in catalog['entries'] if e['name'] == name) for catalog, name in
                       zip(catalogs, ['project_overview', 'project_overview', 'counted'])]
            cancelled = threading.Event(); storage_entered = threading.Event()
            def before():
                storage_entered.set()
                db.set_setting('concurrent-before-send', cycle)
            with ThreadPoolExecutor(3) as pool:
                with db.transaction():
                    pending = pool.submit(call, slow, entries[2], {'delay': 30}, before, cancelled.is_set)
                    assert storage_entered.wait(2)
                    # The ledger callback is blocked on this writer; two other
                    # real subprocess sessions must still finish their reads.
                    reads = [pool.submit(call, server, entry, {}) for server, entry in zip(builtins, entries)]
                    for read in reads:
                        assert read.result(timeout=2)[0]['structuredContent']['project_id'] == pid
                try:
                    deadline = time.monotonic() + 2
                    while (not counter.exists() or len(counter.read_bytes().splitlines()) <= cycle) and time.monotonic() < deadline:
                        time.sleep(.01)
                    assert len(counter.read_bytes().splitlines()) == cycle + 1
                    # This request queues behind the long invocation, consumes
                    # no send attempt, and must leave its owner alive.
                    sent = threading.Event()
                    with pytest.raises(TimeoutError):
                        call(slow, entries[2], {}, sent.set, timeout=.1)
                    assert not sent.is_set()
                    assert not pending.done()
                finally:
                    cancelled.set()
                with pytest.raises(InterruptedError):
                    pending.result(timeout=3)
            connections.shutdown()
            assert not connections._sessions
            assert connections._thread is None
            assert all(process.returncode is not None for process in created)
        assert len(created) == 9
        assert counter.read_bytes().splitlines() == [b'effect'] * 3
        assert not any(thread.name == 'mcp-session-loop' for thread in threading.enumerate())
    finally:
        connections.shutdown()


async def _gather(*calls):
    return await asyncio.gather(*calls)
