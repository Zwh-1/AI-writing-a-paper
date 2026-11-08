"""One event loop and bounded, exclusive stdio sessions per worker process."""
import asyncio
import atexit
from contextlib import asynccontextmanager
import threading
from .contracts import digest

_lock = threading.Lock()
_loop = None
_thread = None
_sessions = {}
IDLE_SECONDS = 900
MAX_SESSIONS = 8


def sync(awaitable):
    global _loop, _thread
    with _lock:
        if _loop is None:
            _loop = asyncio.new_event_loop()
            _thread = threading.Thread(target=_loop.run_forever, name='mcp-session-loop', daemon=True)
            _thread.start()
    return asyncio.run_coroutine_threadsafe(awaitable, _loop).result()


class Session:
    def __init__(self, opener):
        self.ready = asyncio.get_running_loop().create_future()
        self.stop = asyncio.Event(); self.lock = asyncio.Lock()
        self.used = asyncio.get_running_loop().time()
        self.task = asyncio.create_task(self.own(opener))

    async def own(self, opener):
        try:
            async with opener() as client:
                self.ready.set_result(client)
                while not self.stop.is_set():
                    try: await asyncio.wait_for(self.stop.wait(), timeout=5)
                    except TimeoutError:
                        if not self.lock.locked() and asyncio.get_running_loop().time() - self.used >= IDLE_SECONDS: break
        except BaseException as error:
            if not self.ready.done(): self.ready.set_exception(error)
        finally:
            if not self.ready.done(): self.ready.cancel()

    async def close(self):
        self.stop.set()
        await self.task


@asynccontextmanager
async def pooled(key, opener):
    # Config hash includes account and protocol version; data directories never share sessions.
    key = digest(key)
    session = _sessions.get(key)
    if session is None or session.task.done():
        for stale in [k for k, v in _sessions.items() if v.task.done()]: _sessions.pop(stale, None)
        if len(_sessions) >= MAX_SESSIONS:
            idle = [(v.used, k, v) for k, v in _sessions.items() if not v.lock.locked()]
            if not idle:
                from .contracts import fail
                fail('CONNECTION_LIMIT', 'MCP连接池已满，请等待在途调用完成', 409)
            _, old_key, old = min(idle); await old.close(); _sessions.pop(old_key, None)
        session = _sessions[key] = Session(opener)
    async with session.lock:
        try:
            if session.task.done():
                from .contracts import fail
                fail('CONNECTION_EXPIRED', '等待期间连接已结束；不会自动重发原调用', 409)
            yield await session.ready
        except BaseException:
            await session.close(); _sessions.pop(key, None)
            raise
        finally: session.used = asyncio.get_running_loop().time()


async def close_all():
    sessions = list(_sessions.values()); _sessions.clear()
    for session in sessions: await session.close()


def shutdown():
    if _loop and _loop.is_running():
        try: asyncio.run_coroutine_threadsafe(close_all(), _loop).result(timeout=10)
        except Exception: pass
        _loop.call_soon_threadsafe(_loop.stop)


atexit.register(shutdown)
