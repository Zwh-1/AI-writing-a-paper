"""Isolated stopped task for failure diagnostics; no worker or paid requests."""
import json
import os
import sys
import tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / '.runtime/python-deps'),
    str(ROOT / '.runtime/advanced-deps'), str(ROOT / 'backend'), str(ROOT / 'tests')]

if __name__ == '__main__':
    import pytest
    import uvicorn
    from test_workbench import client
    from test_paper_writing import manuscript, launch
    from app import db
    import app.main as main
    port = int(os.environ.get('PAPER_FAILURE_TEST_PORT', '18883'))
    directory = Path(tempfile.mkdtemp(prefix='paper-failure-', dir=ROOT / '.runtime'))
    patch = pytest.MonkeyPatch()
    fixture = client.__wrapped__(directory, patch)
    c = next(fixture)
    env = manuscript.__wrapped__(c, patch)
    response = launch(env)
    assert response.status_code == 200, response.text
    task = response.json()
    db.execute("UPDATE tasks SET status='failed',error=?,phase=?,result=? WHERE id=?",
        ('database is locked', '正在起草：第三章 需求分析',
         db.dumps({'schema':'whole_paper.v2','paper_sections':[],
                   'total_sections':5,'complete':False}), task['id']))
    patch.setattr(main, 'PORT', port)
    folder = ROOT / '.runtime/paper-failure-reasons-20261130'
    (folder / 'fixture.json').write_text(json.dumps({'port':port,
        'project_id':env['pid'],'section_id':env['sections'][2]['id'],
        'task_id':task['id'],'data_directory':str(directory),'synthetic_model':True}),encoding='utf-8')
    try:
        uvicorn.run(main.app,host='127.0.0.1',port=port,log_level='warning',access_log=False)
    finally:
        try: next(fixture)
        except StopIteration: pass
        patch.undo()
