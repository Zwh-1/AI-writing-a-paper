"""Project-owned assistant records, portable with the existing settings registry."""
from fastapi import HTTPException
from . import db, security

PREFIX = 'work_assistant:'


def get(pid, kind, identity, default=None):
    return db.setting(f'{PREFIX}{pid}:{kind}:{identity}', default)


def put(pid, kind, identity, value):
    security.require_project(pid)
    db.set_setting(f'{PREFIX}{pid}:{kind}:{identity}', value)
    return value


def records(pid, kind):
    # Prefix comparison avoids SQL wildcard interpretation of project IDs.
    prefix = f'{PREFIX}{pid}:{kind}:'
    return [db.loads(row['value'], {}) for row in db.rows(
        'SELECT value FROM settings WHERE key>=? AND key<? ORDER BY key', (prefix, prefix+'\uffff'))]


def section(pid, sid):
    row = db.one("SELECT * FROM sections WHERE id=? AND project_id=? AND state!='archived'", (sid, pid))
    if not row:
        raise HTTPException(404, '章节不存在或不属于当前项目')
    return row


def original(pid, fid):
    row = db.one('SELECT * FROM files WHERE id=? AND project_id=? AND active=1', (fid, pid))
    if not row:
        raise HTTPException(404, '资料不存在、已停用或不属于当前项目')
    return row
