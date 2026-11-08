"""Disposable local MCP UI server; model generation is explicitly disabled."""
import runpy
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
runpy.run_path(str(ROOT/'runner.py'), run_name='fixture_runtime')
from app import db, tasks, config
db.init()
def deny_model(*args, **kwargs): raise RuntimeError('MCP free browser acceptance forbids model generation')
tasks.model_call = deny_model
threading.Thread(target=tasks.run_forever, daemon=True).start()
import uvicorn
uvicorn.run('app.main:app', host='127.0.0.1', port=config.PORT, log_level='warning', access_log=False)
