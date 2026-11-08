"""Disposable internal-research fixture. All provider responses are synthetic."""
import os
import runpy
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / os.environ.get('PAPER_INVESTIGATION_FIXTURE_OUTPUT', '.runtime/internal-research-browser-20261108')
OUTPUT.mkdir(parents=True, exist_ok=True)
os.environ['PAPER_DATA_DIR'] = tempfile.mkdtemp(prefix='investigation-browser-', dir=ROOT / '.runtime')
os.environ['PAPER_SESSION_DIR'] = str(OUTPUT)
os.environ['PAPER_PORT'] = '8893'
runpy.run_path(str(ROOT / 'runner.py'), run_name='runtime_setup')
import sys
sys.path.insert(0, str(ROOT / 'tests'))
import pytest
import uvicorn
from test_workbench import client, project, file
from test_paper_writing import manuscript
from app import db, tasks, provider, model_install, security
import app.main as main

patch = pytest.MonkeyPatch()
directory = Path(tempfile.mkdtemp(prefix='investigation-fixture-', dir=ROOT / '.runtime'))
fixture = client.__wrapped__(directory, patch)
c = next(fixture)
env = manuscript.__wrapped__(c, patch)
# This fixture supplies standard writer/chat responses; deep research has its
# own SDK fixture and must not inherit an evolving application default here.
db.set_setting('research_policy:' + env['pid'], {'depth': 'standard'})
original = file(c, env['pid'], '调查验收原文：权限检查仅对项目成员生效，线上效果尚未验证。')
other = project(c, '调查验收 · 项目乙')
patch.setattr(main, 'PORT', 8893)
patch.setattr(model_install, 'status', lambda name: {'ready': False})
synthetic_writer = provider.generate
captured = []
(OUTPUT / 'model-inputs.json').write_text('[]', encoding='utf-8')

def generate(system, user, images=None):
    payload = db.loads(user)
    if payload.get('investigation'):
        captured.append(payload)
        (OUTPUT / 'model-inputs.json').write_text(db.dumps(captured), encoding='utf-8')
    if 'originals' in payload and 'messages' in payload:
        return {'text': db.dumps({'text': '调查验收合成回复：已保留适用条件，仍需核对原文。', 'citations': []}),
                'usage': {}, 'cost': .001, 'remote_id': 'investigation-chat-fixture', 'request_hash': 'fixture'}
    return synthetic_writer(system, user, images)

patch.setattr(provider, 'generate', generate)
(OUTPUT / 'fixture.json').write_text(db.dumps({'port': 8893, 'project_id': env['pid'], 'other_project_id': other,
    'section_id': env['sections'][2]['id'], 'file_id': original['id'], 'data_directory': str(directory)}), encoding='utf-8')
threading.Thread(target=tasks.run_forever, daemon=True).start()
try:
    uvicorn.run(main.app, host='127.0.0.1', port=8893, log_level='warning', access_log=False)
finally:
    tasks.STOP.set()
    try: next(fixture)
    except StopIteration: pass
    patch.undo()
