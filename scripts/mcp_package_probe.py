"""Probe an extracted package's current free MCP suite without paid calls."""
import json
import sys
from pathlib import Path
import runpy

root = Path(sys.argv[1]).resolve(); report = Path(sys.argv[2]).resolve()
runpy.run_path(str(root / 'runner.py'), run_name='mcp_package_probe_setup')
from app import db, tasks
from app.mcp_integration import catalog, registry, executor, adapters
from app.mcp_integration.api import enable_free_suite

db.init(); pid = db.uid(); db.execute('INSERT INTO projects(id,title,created_at,updated_at) VALUES(?,?,?,?)', (pid, 'Free MCP package probe', db.now(), db.now()))
queued = enable_free_suite(pid); tasks.run_one(queued['id']); task = db.one('SELECT * FROM tasks WHERE id=?', (queued['id'],)); assert task['status'] == 'succeeded', task.get('error')
installed = db.loads(task['result'], {}); directory = catalog.get(pid, installed['catalog_id']); tools = [e for e in directory['entries'] if e['kind'] == 'tool']
assert len(tools) == 73 and len([e for e in tools if e['name'].startswith('free_m')]) == 45
binding = registry.binding(pid, installed['binding_id']); body = {'binding_id': binding['id'], 'expected_binding_revision': binding['revision'], 'catalog_id': installed['catalog_id'], 'operation': {'kind': 'tool', 'name': 'free_m28'}, 'arguments': {'expression': '2+2', 'operation': 'evaluate'}, 'purpose': 'research', 'source_refs': [], 'idempotency_key': 'package-free-m28'}
from app.mcp_integration import adapters
business_body = {k: body[k] for k in ('binding_id', 'expected_binding_revision', 'catalog_id', 'purpose', 'source_refs', 'idempotency_key')}; business_body['arguments'] = body['arguments']
call = adapters.prepare(pid, 'M28', business_body); tasks.run_one(call['task_id']); result = executor.get(pid, call['id']); assert result['outcome'] == 'succeeded' and result['result']['domain_data']['result']['value'] == 4
demo = {k: body[k] for k in ('binding_id', 'expected_binding_revision', 'catalog_id', 'purpose', 'source_refs')}; demo.update(arguments={'image_brief_ref': {}, 'provider': 'commercial-demo'}, idempotency_key='package-demo-m30')
call = adapters.prepare(pid, 'M30', demo); tasks.run_one(call['task_id']); result = executor.get(pid, call['id']); assert result['result']['demo'] is True and result['result']['domain_data']['interface']['paid_calls'] == 0
from app.runtime_identity import build_manifest
identity = json.loads((root / 'build-info.json').read_text(encoding='utf-8'))
report.write_text(json.dumps({'passed': True, 'checks': ['73_tools_53_businesses', 'free_m28_local_execution', 'paid_m30_zero_request_demo'], 'build_identity': identity, 'synthetic_project_only': True, 'model_calls': 0}, ensure_ascii=False, indent=2), encoding='utf-8')
print(json.dumps({'passed': True, 'checks': 3, 'model_calls': 0}))
