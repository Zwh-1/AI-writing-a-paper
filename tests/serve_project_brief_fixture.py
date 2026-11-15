"""Isolated synthetic brief fixture. No real credentials or model transport."""
import os
import runpy
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / '.runtime' / 'project-brief'
OUTPUT.mkdir(parents=True, exist_ok=True)
os.environ['PAPER_DATA_DIR'] = tempfile.mkdtemp(prefix='data-', dir=OUTPUT)
os.environ['PAPER_PORT'] = '8897'
os.environ['PAPER_SESSION_DIR'] = str(OUTPUT)
runpy.run_path(str(ROOT / 'runner.py'), run_name='runtime_setup')
from app import config, db, tasks, parsers, security
from app.writing_agent import repository

db.init()
pid, stamp = db.uid(), db.now()
db.execute('INSERT INTO projects(id,title,brief,target_words,budget,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
           (pid, '校园费用管理系统的设计与实现', db.dumps({'question': '手动研究问题'}), 8000, 5, stamp, stamp))
db.set_setting('research_policy:' + pid, {'depth': 'standard'})
original, _ = parsers.register_file(pid, '开题报告.txt', '研究内容：校园费用信息管理。采用分层架构与需求分析，覆盖记录、审核和统计。作者：张三。'.encode(), 'draft')
parsers.parse_file(original['id'])
private, _ = parsers.register_file(pid, '机密开发文档.txt', '这份材料只能在本地使用。'.encode(), 'draft')
parsers.parse_file(private['id'])
db.execute("UPDATE files SET egress='local_only' WHERE id=?", (private['id'],))
repo = OUTPUT / 'synthetic-repo'; repo.mkdir(exist_ok=True)
(repo / 'README.md').write_text('毕业项目采用 FastAPI 和 SQLite 实现费用记录、审核与统计。', encoding='utf-8')
binding = repository.bind(pid, {'root': str(repo.resolve()), 'egress': 'selected_content'})
repository.capture(pid, binding['id'])
security.key_status = lambda *a, **kw: {'configured': True, 'last4': 'fake'}


def fake_model(task, system, user, manifest, **kwargs):
    context = db.loads(user)['sources']
    source = next((s for s in context if s['kind'] == 'document'), context[0])
    time.sleep(1.8)
    values = {'question': 'AI 研究问题：如何集中管理校园费用信息？', 'objective': 'AI 研究目标：形成可追溯的费用记录与审核流程。',
              'method': 'AI 方法：采用需求分析与分层架构。', 'scope': 'AI 研究范围：费用记录、审核和统计；测试结果待补。', 'author': '张三'}
    return {'text': db.dumps({'fields': {k: {'value': v, 'evidence': [{'source_id': source['id'], 'quote': source['text']}]} for k, v in values.items()}, 'gaps': ['待补实际测试记录']})}


tasks.model_call = fake_model
threading.Thread(target=tasks.run_forever, daemon=True).start()
(OUTPUT / 'fixture.json').write_text(db.dumps({'pid': pid, 'port': config.PORT}), encoding='utf-8')
import uvicorn
uvicorn.run('app.main:app', host='127.0.0.1', port=config.PORT, log_level='warning', access_log=False)
