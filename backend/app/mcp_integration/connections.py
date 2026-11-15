"""One event loop and bounded, exclusive stdio sessions per worker process."""
import asyncio
import atexit
from contextlib import asynccontextmanager
import threading
import anyio
from .. import db
from .contracts import digest

_lock = threading.Lock()
_shutdown_lock = threading.Lock()
_loop = None
_thread = None
_sessions = {}
_calls = set()
_gate = None
_closing = False
IDLE_SECONDS = 900
MAX_SESSIONS = 8
CLOSE_SECONDS = 3
SHUTDOWN_SECONDS = 45  # Includes SQLite/vault writes already in progress.


def sync(awaitable):
    global _loop, _thread
    if threading.current_thread() is _thread:
        _reject(awaitable, 'Cannot synchronously wait on the MCP event loop itself')
    if db._ACTIVE.get() is not None:
        _reject(awaitable, 'Finish the SQLite transaction before dispatching MCP work')
    with _lock:
        if _closing:
            _reject(awaitable, 'MCP event loop is shutting down')
        if _loop is None:
            _loop = asyncio.new_event_loop()
            _thread = threading.Thread(target=_loop.run_forever, name='mcp-session-loop', daemon=True)
            _thread.start()
        call = Call(awaitable)
        loop = _loop
        future = asyncio.run_coroutine_threadsafe(call.run(), loop)
    try:
        return future.result()
    except BaseException:
        if not future.done():
            # Native Future.cancel() bypasses AnyIO's protection around ledger
            # writes. Request structured cancellation and wait for its cleanup.
            loop.call_soon_threadsafe(call.cancel)
            try: future.result(timeout=SHUTDOWN_SECONDS)
            except BaseException: pass
        raise


class Call:
    def __init__(self, awaitable):
        self.awaitable = awaitable
        self.scope = None
        self.cancelled = False
        self.task = None

    def cancel(self):
        self.cancelled = True
        if self.scope is not None: self.scope.cancel()

    async def run(self):
        self.task = asyncio.current_task()
        _calls.add(self)
        try:
            with anyio.CancelScope() as self.scope:
                if self.cancelled: self.scope.cancel()
                result = await self.awaitable
            if self.scope.cancel_called: raise InterruptedError('MCP调用因关闭而取消，已等待在途存储操作结束')
            return result
        finally:
            _calls.discard(self)


def _reject(awaitable, message):
    if hasattr(awaitable, 'close'):
        awaitable.close()
    raise RuntimeError(message)


def gate():
    global _gate
    if _gate is None:
        _gate = asyncio.Lock()
    return _gate


class Session:
    def __init__(self, opener):
        self.ready = asyncio.get_running_loop().create_future()
        self.ready.add_done_callback(lambda value: None if value.cancelled() else value.exception())
        self.stop = asyncio.Event(); self.lock = asyncio.Lock()
        self.users = 0  # Includes waiters, which must not be evicted as idle.
        self.used = asyncio.get_running_loop().time()
        self.task = asyncio.create_task(self.own(opener))

    async def own(self, opener):
        try:
            async with opener() as client:
                self.ready.set_result(client)
                while not self.stop.is_set():
                    try: await asyncio.wait_for(self.stop.wait(), timeout=5)
                    except TimeoutError:
                        if not self.users and asyncio.get_running_loop().time() - self.used >= IDLE_SECONDS: break
        except BaseException as error:
            if not self.ready.done(): self.ready.set_exception(error)
        finally:
            if not self.ready.done(): self.ready.cancel()

    async def close(self):
        self.stop.set()
        # The owner must exit its own SDK task groups. Cancelling a waiter must
        # neither cancel the ready future nor interrupt another caller's owner.
        with anyio.move_on_after(CLOSE_SECONDS, shield=True):
            await asyncio.shield(self.task)
        if not self.task.done():
            self.task.cancel()
            with anyio.move_on_after(CLOSE_SECONDS, shield=True):
                await asyncio.shield(self.task)
        if not self.task.done():
            raise RuntimeError('MCP session did not close within its shutdown deadline')


@asynccontextmanager
async def pooled(key, opener):
    # Config hash includes account and protocol version; data directories never share sessions.
    key = digest(key)
    async with gate():
        session = _sessions.get(key)
        if session is None or session.task.done():
            for stale in [k for k, v in _sessions.items() if v.task.done()]: _sessions.pop(stale, None)
            if len(_sessions) >= MAX_SESSIONS:
                idle = [(v.used, k, v) for k, v in _sessions.items() if not v.users]
                if not idle:
                    from .contracts import fail
                    fail('CONNECTION_LIMIT', 'MCP连接池已满，请等待在途调用完成', 409)
                _, old_key, old = min(idle)
                # Reserve the slot throughout cleanup, including process exit.
                await old.close()
                _sessions.pop(old_key, None)
            session = _sessions[key] = Session(opener)
        session.users += 1
    try:
        async with session.lock:
            try:
                if session.task.done():
                    from .contracts import fail
                    fail('CONNECTION_EXPIRED', '等待期间连接已结束；不会自动重发原调用', 409)
                yield await asyncio.shield(session.ready)
            except BaseException:
                try:
                    await session.close()
                finally:
                    if session.task.done() and _sessions.get(key) is session:
                        _sessions.pop(key, None)
                raise
    finally:
        session.users -= 1
        session.used = asyncio.get_running_loop().time()


async def close_all():
    async with gate():
        sessions = list(_sessions.values())
        try:
            await asyncio.gather(*(session.close() for session in sessions))
        finally:
            for key, session in list(_sessions.items()):
                if session.task.done(): _sessions.pop(key, None)


async def _drain():
    calls = list(_calls)
    for call in calls: call.cancel()
    if calls: await asyncio.gather(*(call.task for call in calls), return_exceptions=True)
    await close_all()
    await asyncio.get_running_loop().shutdown_asyncgens()


def shutdown():
    global _loop, _thread, _gate, _closing
    if threading.current_thread() is _thread:
        raise RuntimeError('Cannot shut down MCP synchronously from its event loop')
    with _shutdown_lock:
        with _lock:
            if _loop is None: return
            loop, thread = _loop, _thread
            _closing = True
        if loop.is_running():
            # On failure keep the loop alive for unfinished cleanup; closing it
            # underneath a protected write would leave a late state mutation.
            asyncio.run_coroutine_threadsafe(_drain(), loop).result(timeout=SHUTDOWN_SECONDS)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=3)
        if thread.is_alive(): raise RuntimeError('MCP event loop failed to stop')
        loop.close()
        with _lock:
            _loop = _thread = _gate = None
            _closing = False
            _sessions.clear()


atexit.register(shutdown)
