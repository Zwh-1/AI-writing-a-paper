"""Operation keys compare original requests, independently of frozen execution inputs."""
import hashlib
import json
from fastapi import HTTPException
from . import db


def signature(kind, payload):
    raw = json.dumps([kind, payload], ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(raw.encode()).hexdigest()


def replay(pid, key, expected, *, author=False):
    if not key:
        return None
    if len(key) > 256 or not key.strip():
        raise HTTPException(422, '无效的提交标识')
    old = db.one('SELECT * FROM tasks WHERE project_id=? AND idempotency_key=?', (pid, key))
    if not old:
        return None
    receipt = db.one('SELECT * FROM task_request_signatures WHERE task_id=?', (old['id'],))
    actual = (receipt or {}).get('author_signature' if author else 'signature')
    if not actual:
        # Exact legacy inputs are safe to compare. Never guess which fields the server added.
        actual = signature(old['kind'], db.loads(old['payload'], {}))
    if actual != expected:
        raise HTTPException(409, '提交标识已使用，请核对原任务及写作要求')
    return old
