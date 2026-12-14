"""Disposable browser acceptance server with synthetic visual transports."""
import os
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'.runtime'/'python-deps'), str(ROOT/'.runtime'/'advanced-deps'), str(ROOT/'backend')]

if __name__ == '__main__':
    import time
    import uvicorn
    port = int(os.environ.get('PAPER_TEST_PORT', '8816'))
    directory = Path(tempfile.mkdtemp(prefix='embedded-visuals-', dir=ROOT/'.runtime'))
    os.environ.update(PAPER_DATA_DIR=str(directory), PAPER_PORT=str(port))
    from app import db, security, tasks, documents, image_generation, expense_evidence
    from app.main import app
    db.init()
    expense_evidence.DEFAULT_POLICY = {'require_pricing_basis': False, 'block_on_unresolved': False}
    pid, sid, stamp = db.uid(), db.uid(), db.now()
    db.execute('INSERT INTO projects(id,title,created_at,updated_at) VALUES(?,?,?,?)', (pid, '内嵌图表隔离验收', stamp, stamp))
    db.execute('INSERT INTO sections(id,project_id,title,kind,position) VALUES(?,?,?,?,?)', (sid, pid, '打印申请设计', 'system_design', 0))
    revision = documents.save(security.require_section(sid), documents.text_document('账户模块负责登录认证。\n打印申请校验剩余配额，充足时创建打印订单。\n统计模块用于管理员查看任务记录。'), None)
    def synthetic(task, system, user, manifest, images=None):
        value = db.loads(user)
        if '恢复' in value.get('instruction', ''):
            time.sleep(2)
        spec = value.get('current_spec') or ({'kind': 'three_line_table', 'title': '配额表', 'headers': ['项目', '数值'], 'rows': [['配额', '12.00']], 'note': '原始数据'} if value['kind'] == 'three_line_table' else
            {'kind': 'flowchart', 'title': '打印申请流程', 'nodes': [{'id': 'quota', 'label': '校验配额'}, {'id': 'order', 'label': '创建打印订单'}], 'edges': [{'source': 'quota', 'target': 'order'}]})
        spec['title'] = value.get('title') or spec['title']
        return {'text': db.dumps({'spec': spec, 'missing_materials': []}), 'run_id': 'synthetic-embedded-visual'}
    tasks.model_call = synthetic
    from app import provider
    def no_external_http(*args, **kwargs):raise RuntimeError('External provider HTTP is disabled in this isolated fixture')
    provider.client = no_external_http
    security.save_key('fixture-image-key', image_generation.PROFILE)
    def synthetic_image(*args, **kwargs):
        import base64
        import io
        from PIL import Image
        stream = io.BytesIO(); Image.new('RGB', (2048, 1152), 'white').save(stream, format='PNG')
        return {'model': 'gpt-image-2', 'data': [{'b64_json': base64.b64encode(stream.getvalue()).decode()}], 'usage': {'input_tokens': 10, 'output_tokens': 20}}
    image_generation.request_image = synthetic_image
    output = Path(os.environ.get('PAPER_VISUAL_TEST_OUTPUT',str(ROOT/'.runtime'/'embedded-visuals-qa'))); output.mkdir(parents=True,exist_ok=True)
    (output/'fixture.json').write_text(db.dumps({'port': port, 'project_id': pid, 'section_id': sid, 'directory': str(directory), 'synthetic_ai': True,
        'nodes': db.loads(revision['document'])['content']}), encoding='utf-8')
    def fixture_worker():
        from app.runtime_identity import worker_heartbeat
        with worker_heartbeat():tasks.run_forever()
    worker = threading.Thread(target=fixture_worker, daemon=True); worker.start()
    try:
        uvicorn.run(app, host='127.0.0.1', port=port, log_level='warning', access_log=False)
    finally:
        tasks.STOP.set(); worker.join(timeout=5)
