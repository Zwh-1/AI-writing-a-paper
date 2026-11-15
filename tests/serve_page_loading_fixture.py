"""Isolated page-loading browser fixture, with no live account or worker."""
import os
import runpy
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / '.runtime' / 'page-loading'
OUTPUT.mkdir(parents=True, exist_ok=True)
os.environ['PAPER_DATA_DIR'] = tempfile.mkdtemp(prefix='data-', dir=OUTPUT)
os.environ.setdefault('PAPER_PORT', '8894')
os.environ['PAPER_SESSION_DIR'] = str(OUTPUT)
runpy.run_path(str(ROOT / 'runner.py'), run_name='runtime_setup')
from app import config, db, tasks

db.init()
pid, stamp = db.uid(), db.now()
with db.transaction():
    db.execute('INSERT INTO projects(id,title,created_at,updated_at) VALUES(?,?,?,?)', (pid, '页面加载验证项目', stamp, stamp))
    for index in range(600):
        meta = {'provider': {'base_url': 'https://fixture.invalid/v1', 'model': 'fixture-model', 'protocol': 'openai', 'currency': 'USD'}, 'fixture': 'x' * 3000}
        db.execute('INSERT INTO generation_runs(id,project_id,status,model,protocol,manifest,usage,cost,reserved,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
                   (f'fixture-{index:04}', pid, 'completed' if index < 240 else 'rejected', 'fixture-model', 'openai', db.dumps(meta), '{}', None, 1, stamp))

def reject_model_call(*args, **kwargs):
    raise AssertionError('Browser fixture must never call a model')

tasks.model_call = reject_model_call
(OUTPUT / 'fixture.json').write_text(db.dumps({'pid': pid, 'port': config.PORT}), encoding='utf-8')
import uvicorn
uvicorn.run('app.main:app', host='127.0.0.1', port=config.PORT, log_level='warning', access_log=False)
