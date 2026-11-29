"""Bounded read-through cache. SQLite commits invalidate both memory and Redis.

Only explicitly approved read routes use this module, after authentication.
Redis is optional and a connection failure opens a short circuit breaker.
"""
import hashlib
import json
import os
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path

from fastapi.responses import Response
from . import db

ROUTES = {'/api/v1/projects', '/api/v1/projects/{pid}', *(
    '/api/v1/projects/{pid}/' + name for name in
    ('files', 'sections', 'facts', 'references', 'terms', 'findings', 'mentor-tasks', 'audit', 'materials/summary-status'))}
TTL = 15
MAX_ENTRIES = 128
MAX_BYTES = 32 * 1024 * 1024
MAX_BODY = 4 * 1024 * 1024


class CommitVersion:
    """data_version is meaningful only on the same persistent SQLite connection."""
    def __init__(self):
        self.lock = threading.Lock()
        self.connection = None
        self.identity = None
        self.version = None
        self.epoch = uuid.uuid4().hex

    def current(self):
        with self.lock:
            location = Path(db.DB_PATH).resolve()
            info = location.stat()
            identity = (str(location), info.st_dev, info.st_ino)
            if self.identity != identity:
                if self.connection is not None:
                    self.connection.close()
                import sqlite3
                self.connection = sqlite3.connect(location.as_uri() + '?mode=ro', uri=True,
                                                 timeout=.2, check_same_thread=False)
                self.identity = identity
                self.version = None
            version = self.connection.execute('PRAGMA data_version').fetchone()[0]
            if version != self.version:
                self.version = version
                self.epoch = uuid.uuid4().hex
            return self.epoch

    def close(self):
        with self.lock:
            if self.connection is not None:
                self.connection.close()
            self.connection = self.identity = self.version = None


class ReadCache:
    def __init__(self):
        self.versions = CommitVersion()
        self.lock = threading.Lock()
        self.flights = [threading.Lock() for _ in range(64)]
        self.entries = OrderedDict()
        self.bytes = 0
        self.redis = None
        self.redis_url = None
        self.retry_at = 0
        self.counters = {'memory_hits': 0, 'redis_hits': 0, 'misses': 0, 'redis_errors': 0}

    def _client(self):
        if time.monotonic() < self.retry_at:
            return None
        # Configuration is deliberately outside the DB so caching never queries
        # the settings table on every request. Never expose this URL in status.
        url = os.environ.get('PAPER_REDIS_URL', '')
        if not url:
            from .config import DATA
            try:
                url = json.loads((DATA / 'read-cache.json').read_text(encoding='utf-8-sig')).get('redis_url', '')
            except (OSError, ValueError, TypeError, AttributeError):
                pass
        if not url:
            return None
        if self.redis is not None and self.redis_url == url:
            return self.redis
        try:
            from redis import Redis
            from redis.retry import Retry
            from redis.backoff import NoBackoff
            client = Redis.from_url(url, socket_connect_timeout=.08, socket_timeout=.08,
                                    retry=Retry(NoBackoff(), 0), max_connections=8)
            self.redis, self.redis_url = client, url
            return client
        except Exception:
            self._redis_failed()
            return None

    def _redis_failed(self):
        self.retry_at = time.monotonic() + 30
        self.counters['redis_errors'] += 1

    def _remember(self, key, body):
        with self.lock:
            old = self.entries.pop(key, None)
            if old is not None:
                self.bytes -= len(old[1])
            self.entries[key] = (time.monotonic() + TTL, body)
            self.bytes += len(body)
            while len(self.entries) > MAX_ENTRIES or self.bytes > MAX_BYTES:
                _, (_, removed) = self.entries.popitem(last=False)
                self.bytes -= len(removed)

    def _lookup(self, key):
        with self.lock:
            item = self.entries.pop(key, None)
            if item:
                if item[0] > time.monotonic():
                    self.entries[key] = item
                    self.counters['memory_hits'] += 1
                    return item[1], 'memory'
                self.bytes -= len(item[1])
        client = self._client()
        if client is not None:
            try:
                body = client.get(key)
                if body is not None and len(body) <= MAX_BODY:
                    # Reject malformed cache entries, never poison an API reply.
                    json.loads(body)
                    self._remember(key, body)
                    self.counters['redis_hits'] += 1
                    return body, 'redis'
            except Exception:
                self._redis_failed()
        return None, None

    def response(self, route, values, loader):
        if route not in ROUTES or os.environ.get('PAPER_READ_CACHE', '1') == '0' or db.transaction_active():
            return loader()
        try:
            stamp = self.versions.current()
            arguments = json.dumps(values, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
        except (OSError, ValueError, TypeError):
            return loader()
        except Exception:
            # Replaced/temporarily unavailable DB: let the owning route report it.
            return loader()
        key = 'paper:read:v1:' + stamp + ':' + hashlib.sha256((route + arguments).encode()).hexdigest()
        flight = self.flights[int(key[-4:], 16) % len(self.flights)]
        with flight:
            body, tier = self._lookup(key)
            if body is not None and self.versions.current() == stamp:
                return Response(body, media_type='application/json', headers={
                    'X-Read-Cache': tier, 'Cache-Control': 'private, no-store'})
            self.counters['misses'] += 1
            response = loader()
            # Response objects with cookies, background work or route headers
            # retain their original semantics and are not stored.
            if (isinstance(response, Response) and response.status_code == 200
                    and response.background is None
                    and response.headers.get('content-type', '').startswith('application/json')
                    and not any(k not in ('content-length', 'content-type') for k in response.headers)
                    and len(response.body) <= MAX_BODY
                    and self.versions.current() == stamp):
                self._remember(key, response.body)
                client = self._client()
                if client is not None:
                    try:
                        client.setex(key, TTL, response.body)
                    except Exception:
                        self._redis_failed()
                response.headers['X-Read-Cache'] = 'miss'
                response.headers['Cache-Control'] = 'private, no-store'
            return response

    def status(self):
        with self.lock:
            return {**self.counters, 'entries': len(self.entries), 'bytes': self.bytes,
                    'ttl_seconds': TTL, 'redis_configured': bool(self.redis_url),
                    'redis_circuit_open': time.monotonic() < self.retry_at}

    def close(self):
        self.versions.close()
        if self.redis is not None:
            self.redis.close()


cache = ReadCache()
