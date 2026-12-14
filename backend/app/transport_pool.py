"""Opt-in bounded process-local HTTP clients. Leased clients survive retirement until released."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import threading
import time

request_guard = ContextVar('http_request_guard', default=None)


@dataclass
class Entry:
    client: object
    touched: float
    leases: int = 0
    retired: bool = False


class ClientPool:
    def __init__(self, maximum=8, idle=60):
        self.maximum, self.idle = maximum, idle
        self.lock = threading.Lock()
        self.entries = {}

    def _retire(self, key):
        entry = self.entries.pop(key)
        entry.retired = True
        if not entry.leases: entry.client.close()

    @contextmanager
    def borrow(self, key, factory, guard, observe):
        started = time.monotonic()
        with self.lock:
            for old, item in list(self.entries.items()):
                if not item.leases and started - item.touched >= self.idle: self._retire(old)
            hit = key in self.entries
            if not hit:
                if len(self.entries) >= self.maximum:
                    self._retire(min(self.entries, key=lambda k: self.entries[k].touched))
                self.entries[key] = Entry(factory(), started)
            entry = self.entries[key]
            entry.leases += 1
        token = request_guard.set(guard)
        try:
            observe(hit, time.monotonic() - started)
            yield entry.client
        finally:
            request_guard.reset(token)
            with self.lock:
                entry.leases -= 1
                entry.touched = time.monotonic()
                if entry.retired and not entry.leases: entry.client.close()

    def close(self):
        with self.lock:
            for key in list(self.entries): self._retire(key)


process_clients = ClientPool()


def observe(scope, hit, seconds):
    from .request_execution import _SCOPE
    from .ai_runtime.telemetry import record
    from .writing_stream import stage
    state = _SCOPE.get()
    if state:
        record(state['task'],stage(state),'http_client','completed',seconds*1000,
               run_id=state['run_id'],attempt_id=(state.get('active') or {}).get('id'),
               pool_scope=scope,client_hit=hit)


def request_hook(request):
    guard = request_guard.get()
    if guard is None:raise RuntimeError('缺少本次连接的请求配置')
    from .provider import _official_request_policy
    from .request_execution import before_http
    _official_request_policy(request)
    before_http(request,*guard)


def trace_transport(request):
    """Only count actual socket/handshake events. Never record request headers or the URL."""
    from .request_execution import _SCOPE
    from .writing_stream import measure
    state = _SCOPE.get()
    if not state:return
    starts={}
    def trace(event, info):
        channel, _, phase=event.rpartition('.')
        kind={'connection.connect_tcp':'tcp_connect','connection.start_tls':'tls_handshake'}.get(channel)
        if not kind:return
        if phase=='started':starts[channel]=time.perf_counter()
        elif phase in ('complete','failed'):
            measure(state,kind,starts.pop(channel,None),error_phase=kind if phase=='failed' else None)
    request.extensions.setdefault('trace',trace)
