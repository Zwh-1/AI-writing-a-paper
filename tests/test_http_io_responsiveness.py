"""Blocking storage work must not stop unrelated HTTP requests."""
import asyncio
import threading

import httpx
import pytest
from fastapi import HTTPException

from test_workbench import client
from app import main, security, exports, expense_evidence


@pytest.mark.parametrize('path,guard,fields', [
    ('/projects/fixture/files', 'project', {}),
    ('/projects/fixture/artifacts', 'project', {}),
    ('/projects/fixture/template', 'project', {}),
    ('/backups/restore', 'restore', {}),
    ('/projects/fixture/references/import', 'permission', {}),
    ('/projects/fixture/references/archive-preview', 'permission', {}),
    ('/projects/fixture/references/archive-import', 'permission', {}),
    ('/projects/fixture/evidence-knowledge/imports/preview', 'permission', {'field': 'files'}),
    ('/projects/fixture/knowledge/transfers/preview', 'permission', {}),
    ('/usage/fixture/receipt', 'receipt', {}),
    ('/projects/fixture/expenses/tariffs/primary', 'permission', {}),
])
def test_upload_storage_wait_keeps_health_responsive(client, monkeypatch, path, guard, fields):
    entered = threading.Event(); release = threading.Event(); finished = threading.Event()

    def blocked(*args, **kwargs):
        entered.set()
        try:
            release.wait(2)
            raise HTTPException(422, 'synthetic storage failure')
        finally:
            finished.set()

    owner, name = {
        'project': (main, 'body_project'), 'permission': (security, 'require_project'),
        'restore': (exports, 'restore_backup'), 'receipt': (expense_evidence, 'settle'),
    }[guard]
    monkeypatch.setattr(owner, name, blocked)

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://testserver',
                                    cookies={'paper_session': security.SESSION_TOKEN},
                                    headers={'X-CSRF-Token': security.SESSION_TOKEN}) as peer:
            pending = asyncio.create_task(peer.post('/api/v1' + path,
                files={fields.get('field', 'file'): ('fixture.zip', b'synthetic fixture')}))
            try:
                while not entered.is_set() and not pending.done():
                    await asyncio.sleep(.01)
                assert entered.is_set(), (await pending).text
                response = await peer.get('/api/v1/health')
                assert response.status_code == 200
                assert not finished.is_set(), 'storage work blocked the HTTP event loop'
            finally:
                release.set()
                response = await pending
            assert response.status_code == 422

    asyncio.run(exercise())


def test_progress_storage_wait_keeps_health_responsive(client, monkeypatch):
    entered = threading.Event(); release = threading.Event(); finished = threading.Event()
    original = main.db.rows
    monkeypatch.setattr(main, 'task', lambda tid: {'id': tid})

    def rows(sql, *args, **kwargs):
        if 'FROM task_events' not in sql:
            return original(sql, *args, **kwargs)
        entered.set()
        try:
            release.wait(2)
            return []
        finally:
            finished.set()

    monkeypatch.setattr(main.db, 'rows', rows)
    original_one = main.db.one
    monkeypatch.setattr(main.db, 'one', lambda sql, *args, **kwargs:
        {'status': 'succeeded'} if sql.startswith('SELECT status FROM tasks') else original_one(sql, *args, **kwargs))

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://testserver',
                                    cookies={'paper_session': security.SESSION_TOKEN}) as peer:
            pending = asyncio.create_task(peer.get('/api/v1/tasks/fixture/events'))
            try:
                while not entered.is_set() and not pending.done():
                    await asyncio.sleep(.01)
                assert entered.is_set()
                assert (await peer.get('/api/v1/health')).status_code == 200
                assert not finished.is_set(), 'progress polling blocked the HTTP event loop'
            finally:
                release.set()
                response = await pending
            assert 'event: done' in response.text

    asyncio.run(exercise())
