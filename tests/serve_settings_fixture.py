"""Isolated settings UI fixture; contains synthetic projects and no credentials."""
import os
import runpy
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / '.runtime' / 'settings-redesign'
OUTPUT.mkdir(parents=True, exist_ok=True)
os.environ['PAPER_DATA_DIR'] = tempfile.mkdtemp(prefix='data-', dir=OUTPUT)
os.environ.setdefault('PAPER_PORT', '8899')
os.environ['PAPER_SESSION_DIR'] = str(OUTPUT)
runpy.run_path(str(ROOT / 'runner.py'), run_name='runtime_setup')
from app import config, db, tasks  # noqa: E402

db.init()
pid, stamp = db.uid(), db.now()
db.execute('INSERT INTO projects(id,title,created_at,updated_at) VALUES(?,?,?,?)', (pid, '设置体验验证项目', stamp, stamp))


def reject_model_call(*args, **kwargs):
    raise AssertionError('Settings UI validation must never call a model')


tasks.model_call = reject_model_call
(OUTPUT / 'fixture.json').write_text(db.dumps({'pid': pid, 'port': config.PORT}), encoding='utf-8')
import uvicorn  # noqa: E402

uvicorn.run('app.main:app', host='127.0.0.1', port=config.PORT, log_level='warning', access_log=False)
