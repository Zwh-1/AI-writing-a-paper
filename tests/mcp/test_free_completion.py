"""Free completion acceptance with actual HTTP writes and isolated restoration."""
import base64
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import sys
import threading

import anyio
import pytest
from fastapi import HTTPException
from test_workbench import client, project
from test_free_suite import setup_free
from app import db, resource_refs, tasks, security, reference_service
from app.mcp_integration import providers, adapters, registry, executor


@contextmanager
def storage():
    state = {'raw': b'', 'version': None, 'puts': 0, 'posts': []}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_): pass
        def do_PUT(self):
            raw = self.rfile.read(int(self.headers['Content-Length']))
            valid = self.headers.get('If-Match') == state['version'] if state['version'] else self.headers.get('If-None-Match') == '*'
            if state['version'] and self.headers.get('If-None-Match') == '*': valid = False
            if not valid: self.send_response(412); self.end_headers(); return
            state.update(raw=raw, version='"' + hashlib.sha256(raw).hexdigest() + '"', puts=state['puts'] + 1)
            self.send_response(201); self.send_header('ETag', state['version']); self.send_header('Content-Length', '0'); self.end_headers()
        def do_GET(self):
            self.send_response(200); self.send_header('ETag', state['version'] or '"empty"'); self.send_header('Content-Length', str(len(state['raw']))); self.end_headers(); self.wfile.write(state['raw'])
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers['Content-Length']))); state['posts'].append(request)
            value = {'response': json.dumps(state.get('model_result', {'sections': [{'title': 'Actual local response'}], 'task_method_map': []})), 'eval_count': 12}
            raw = json.dumps(value).encode(); self.send_response(200); self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)
    peer = ThreadingHTTPServer(('127.0.0.1', 0), Handler); worker = threading.Thread(target=peer.serve_forever, daemon=True); worker.start()
    try: yield 'http://127.0.0.1:' + str(peer.server_port), state
    finally: peer.shutdown(); worker.join(timeout=5); peer.server_close()


def approved_write(client, pid, installed, identity, arguments, key):
    binding = registry.binding(pid, installed['binding_id'])
    if binding['policy']['read_only']:
        binding = registry.save_binding(pid, {'expected_revision': binding['revision'], 'policy': {**binding['policy'], 'read_only': False}}, binding['id'])
    body = {'binding_id': binding['id'], 'expected_binding_revision': binding['revision'], 'catalog_id': installed['catalog_id'],
            'arguments': arguments, 'purpose': 'research', 'source_refs': [], 'idempotency_key': key}
    preview = client.post(f'/api/v1/projects/{pid}/integrations/mcp/business/{identity}/write-intents', json=body)
    assert preview.status_code == 201, preview.text
    intent = preview.json()
    assert client.post(f'/api/v1/projects/{pid}/integrations/mcp/write-intents/{intent["id"]}/decision', json={'decision': 'approve'}).status_code == 200
    call = adapters.prepare(pid, identity, {**body, 'intent_id': intent['id']}); tasks.run_one(call['task_id'])
    return executor.get(pid, call['id'])


def test_encrypted_webdav_round_trip_precise_approval_conflict_and_fork_restore(client):
    pid = project(client, '免费加密恢复原项目'); root = f'/api/v1/projects/{pid}/integrations/mcp'
    key = base64.b64encode(b'K' * 32).decode()
    assert client.put(root + '/storage-key', json={'secret': key}).status_code == 204
    bundle = client.post(root + '/backup/bundle'); assert bundle.status_code == 201, bundle.text
    with storage() as (origin, state):
        saved = providers.profile(pid, 'M47')
        providers.configure(pid, 'M47', {'expected_revision': saved['revision'], 'config': {'url': origin+'/backup', 'storage_scope': 'backup', 'allowed_origins': [origin], 'allow_private': True}})
        installed = setup_free(client, pid)
        arguments = {'backup_bundle_ref': bundle.json()['backup_bundle_ref'], 'storage_scope': 'backup', 'encryption_profile': {'algorithm': 'AES-GCM'}}
        with pytest.raises(HTTPException): providers.execute(pid, 'M47', arguments)
        call = approved_write(client, pid, installed, 'M47', arguments, 'upload-backup')
        assert call['outcome'] == 'succeeded', call
        assert state['puts'] == 1 and state['raw'].startswith(b'YANTAI-MCP-BACKUP-1\0')
        original = security.safe_object(bundle.json()['sha256']).read_bytes()
        assert state['raw'] != original and not state['raw'].startswith(b'PK')
        conflict = approved_write(client, pid, installed, 'M47', arguments, 'no-overwrite')
        assert conflict['outcome'] != 'succeeded' and state['puts'] == 1
        downloaded = client.post(root + '/backup/fetch'); assert downloaded.status_code == 201, downloaded.text
        ref = downloaded.json()['file_ref']; preview = client.post(root + '/backup/preview', json={'file_ref': ref})
        assert preview.status_code == 200, preview.text
        wrong = client.post(root + '/backup/restore', json={'file_ref': ref, 'expected_sha256': 'wrong'})
        assert wrong.status_code >= 400
        restored = client.post(root + '/backup/restore', json={'file_ref': ref, 'expected_sha256': preview.json()['sha256']})
        assert restored.status_code == 200, restored.text
        assert restored.json()['project_id'] != pid
        new_pid = restored.json()['project_id']
        assert not db.rows('SELECT id FROM mcp_server_grants WHERE project_id=? AND revoked=0', (new_pid,))
        assert not db.rows('SELECT id FROM mcp_bindings WHERE project_id=? AND enabled=1', (new_pid,))
        assert client.put(root + '/storage-key', json={'secret': base64.b64encode(b'X'*32).decode()}).status_code == 204
        assert client.post(root + '/backup/preview', json={'file_ref': ref}).status_code == 409


def test_versioned_bibliography_previews_report_real_missing_fields(client):
    pid = project(client); row = reference_service.save(pid, {'title': 'Incomplete article', 'type': 'J'})
    args = {'style_id': 'gbt7714_2025', 'reference_refs': [resource_refs.make(pid, 'reference', row['id'])]}
    value = providers.execute(pid, 'M44', args)
    assert value['previews'][0]['format_status'] == 'needs_correction'
    assert {'authors', 'year', 'journal'}.issubset({r['field'] for r in value['missing_fields']})
    with pytest.raises(HTTPException): providers.execute(pid, 'M44', {**args, 'style_id': 'unknown'})


def test_board_task_stores_due_date_separately_and_write_replay_is_safe(client):
    pid = project(client); installed = setup_free(client, pid)
    arguments = {'external_board_scope': 'project', 'due_date': '2027-01-02', 'intent': {'text': 'Actual board task'}}
    call = approved_write(client, pid, installed, 'M48', arguments, 'task-once')
    assert call['outcome'] == 'succeeded', call
    rows = providers.execute(pid, 'M48', {'external_board_scope': 'project'})['tasks']
    assert rows[0]['due_date'] == '2027-01-02' and rows[0]['resolution'] == ''
    assert len(rows) == 1


def test_local_model_adapter_uses_only_loopback_and_checks_output_references(client):
    pid = project(client)
    with storage() as (origin, state):
        providers.configure(pid, 'M20', {'expected_revision': 0, 'config': {'local_model': {'url': origin, 'model': 'synthetic-free-model'}}})
        value = providers.execute(pid, 'M20', {'questions': ['A question']})
        assert value['sections'][0]['title'] == 'Actual local response'
        assert value['local_model_receipt']['paid_calls'] == 0 and len(state['posts']) == 1
        from test_workbench import file
        other = project(client, 'Other model reference'); original = file(client, other)
        state['model_result'] = {'sections': [{'title': 'Cross-project injection', 'source_ref': resource_refs.make(other, 'file', original['id'])}], 'task_method_map': []}
        with pytest.raises(HTTPException): providers.execute(pid, 'M20', {'questions': ['A question']})
    saved = providers.profile(pid, 'M20')
    providers.configure(pid, 'M20', {'expected_revision': saved['revision'], 'config': {'local_model': {'url': 'https://paid.example', 'model': 'blocked'}}})
    with pytest.raises(HTTPException): providers.execute(pid, 'M20', {'questions': ['A question']})


def test_real_stdio_overlong_unterminated_frame_is_rejected_and_child_stopped(tmp_path):
    from mcp import StdioServerParameters
    from app.mcp_integration.stdio_transport import bounded_stdio_client, FrameTooLarge
    import psutil
    marker = tmp_path/'pid'; script = tmp_path/'oversize.py'
    script.write_text("import os,sys,time\nfrom pathlib import Path\nPath(sys.argv[1]).write_text(str(os.getpid()))\nsys.stdout.buffer.write(b'x'*(9*1024*1024));sys.stdout.buffer.flush()\ntime.sleep(60)\n")
    async def read():
        with open(os.devnull, 'w') as error:
            with anyio.fail_after(10):
                async with bounded_stdio_client(StdioServerParameters(command=sys.executable, args=['-I', str(script), str(marker)]), error) as (incoming, outgoing):
                    assert isinstance(await incoming.receive(), FrameTooLarge)
    anyio.run(read)
    assert marker.is_file() and not psutil.pid_exists(int(marker.read_text()))
