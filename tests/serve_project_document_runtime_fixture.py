"""Project workflow UI fixture; synthetic HTTP engines, no paid models."""
import base64
import io
import json
import os
import runpy
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / '.runtime' / 'project-document-runtime'
OUTPUT.mkdir(parents=True, exist_ok=True)
os.environ['PAPER_DATA_DIR'] = tempfile.mkdtemp(prefix='data-', dir=OUTPUT)
os.environ['PAPER_SESSION_DIR'] = str(OUTPUT)
os.environ.setdefault('PAPER_PORT', '8898')
runpy.run_path(str(ROOT / 'runner.py'), run_name='runtime_setup')
import httpx
from PIL import Image, ImageDraw
from reportlab.pdfgen import canvas
from app import db, tasks, security, parsers, documents, model_install, config
from app import parsing_service as parsing, execution_service as execution

db.init()
pid, sid, stamp = db.uid(), db.uid(), db.now()
db.execute('INSERT INTO projects(id,title,created_at,updated_at) VALUES(?,?,?,?)', (pid, '文档与绘图项目流程验收', stamp, stamp))
db.execute('INSERT INTO sections(id,project_id,title,kind,position) VALUES(?,?,?,?,?)', (sid, pid, '第三章 数据分析', 'results', 0))
documents.save(security.require_section(sid), documents.text_document('本节保留原始记录，分析图表应与所选数据对应。'), None)
files = {}
for role, name in [('research', 'Research.pdf'), ('rules', 'Rules.pdf')]:
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer)
    pdf.drawString(40, 700, 'Native source for ' + role)
    pdf.save()
    original, _ = parsers.register_file(pid, name, buffer.getvalue(), role)
    parsers.parse_file(original['id'], native_only=True)
    files[role] = original['id']
original, _ = parsers.register_file(pid, 'measurements.csv', b'value\n2\n4\n', 'data')
parsers.parse_file(original['id'], native_only=True)
files['data'] = original['id']
db.set_setting('research_policy:' + pid, {'depth': 'standard'})
model_install.status = lambda name: {'ready': False}


def reject_model_call(*args, **kwargs):
    raise AssertionError('Workflow acceptance must not make a paid model call')


tasks.model_call = reject_model_call
image = Image.new('RGB', (640, 360), 'white')
draw = ImageDraw.Draw(image)
draw.line((70, 40, 70, 300, 590, 300), fill='black', width=3)
draw.rectangle((170, 180, 270, 298), fill='#3b82f6')
draw.rectangle((370, 60, 470, 298), fill='#3b82f6')
draw.text((180, 315), '2', fill='black')
draw.text((380, 315), '4', fill='black')
buffer = io.BytesIO()
image.save(buffer, format='PNG')
encoded_image = base64.b64encode(buffer.getvalue()).decode()


def parse_engine(request):
    if request.method == 'GET':
        return httpx.Response(200, json={'ready': True})
    is_rule = b'Rules.pdf' in request.content
    text = '参考文献必须不少于二十篇。' if is_rule else 'Zirconium 研究采用十二个样本，结论仅适用于实验室条件。'
    return httpx.Response(200, json={'blocks': [{'page': 1, 'text': text, 'bbox': [20, 20, 500, 90]}]})


def execution_engine(request):
    if request.method == 'GET':
        return httpx.Response(200, json={'ready': True, 'image_ready': True})
    payload = json.loads(request.content)
    inputs = {item['name']: base64.b64decode(item['content_base64']) for item in payload['files']}
    manifest = json.loads(inputs['products.json'])
    assert inputs[manifest['products'][0]['filename']] == b'value\n2\n4\n'
    (OUTPUT / 'execution-request.json').write_text(json.dumps({'code': payload['code'], 'products': manifest}, ensure_ascii=False), encoding='utf-8')
    return httpx.Response(200, json={'exit_code': 0, 'stdout': '所选 CSV：2 条观测，均值 3（合成引擎验收）', 'stderr': '', 'images': [{'name': 'project-analysis.png', 'content_base64': encoded_image}]})


parsing.http_client = lambda *a, **k: httpx.Client(transport=httpx.MockTransport(parse_engine))
execution.http_client = lambda *a, **k: httpx.Client(transport=httpx.MockTransport(execution_engine))
execution.settings(pid, {'provider': 'remote-http', 'url': 'http://127.0.0.1:8998'})
(OUTPUT / 'fixture.json').write_text(db.dumps({'pid': pid, 'sid': sid, 'files': files, 'port': config.PORT, 'directory': os.environ['PAPER_DATA_DIR']}), encoding='utf-8')
worker = threading.Thread(target=tasks.run_forever, daemon=True)
worker.start()
import uvicorn
try:
    uvicorn.run('app.main:app', host='127.0.0.1', port=config.PORT, log_level='warning', access_log=False)
finally:
    tasks.STOP.set()
    worker.join(timeout=5)
