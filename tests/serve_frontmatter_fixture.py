"""Isolated cover/declaration UI fixture; never uses real project data or models."""
import io
import os
import runpy
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / '.runtime' / 'frontmatter'
OUTPUT.mkdir(parents=True, exist_ok=True)
os.environ['PAPER_DATA_DIR'] = tempfile.mkdtemp(prefix='data-', dir=OUTPUT)
os.environ['PAPER_PORT'] = '8896'
os.environ['PAPER_SESSION_DIR'] = str(OUTPUT)
runpy.run_path(str(ROOT / 'runner.py'), run_name='runtime_setup')
from app import db, config, tasks
from docx import Document

db.init()
pid, now = db.uid(), db.now()
db.execute('INSERT INTO projects(id,title,created_at,updated_at) VALUES(?,?,?,?)', (pid, '封面与声明功能验证', now, now))
for kind, title in [('cover', '学校指定封面'), ('declaration', '原创性与授权声明')]:
    doc = Document(); doc.add_paragraph(title)
    doc.add_paragraph('仅用于离线功能验证，不含真实论文信息。')
    doc.save(OUTPUT / (kind + '.docx'))


def no_model(*args, **kwargs):
    raise AssertionError('This fixture must not invoke a model')


tasks.model_call = no_model
(OUTPUT / 'fixture.json').write_text(db.dumps({'pid': pid, 'port': config.PORT}), encoding='utf-8')
import uvicorn
uvicorn.run('app.main:app', host='127.0.0.1', port=config.PORT, log_level='warning', access_log=False)
