"""Concrete free provider behavior against synthetic HTTP sources and local originals."""
import base64
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import threading
import pytest
from test_workbench import client, project, file
from app import db, resource_refs, reference_service
from app.mcp_integration import providers


@contextmanager
def peer():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_): pass
        def do_GET(self):
            if '/works' in self.path and '/alex/' not in self.path:
                value = {'message': {'DOI': '10.1234/test', 'title': ['Actual metadata'], 'published': {'date-parts': [[2025]]}, 'author': [{'given': 'A', 'family': 'Writer'}]}}
                if '/works?' in self.path: value = {'message': {'items': [value['message']]}}
                raw = json.dumps(value).encode()
            elif '/alex/' in self.path:
                name = self.path.rsplit('/', 1)[-1]
                value = {'id': 'https://openalex.org/W1', 'title': 'seed', 'referenced_works': ['https://openalex.org/W2']}
                if name == 'W2': value = {'id': 'https://openalex.org/W2', 'title': 'second', 'referenced_works': ['https://openalex.org/W3']}
                raw = json.dumps(value).encode()
            elif self.path == '/zotero':
                raw = json.dumps([{'key': 'A1', 'data': {'title': 'Local Zotero', 'itemType': 'book', 'collections': ['C1']}}]).encode()
            elif self.path == '/standard': raw = '摘要必须说明研究方法。参考文献不得缺少作者信息。'.encode()
            elif self.path == '/dynamic': raw = b'<html><head><title>dynamic</title></head><body><button id="go" onclick="document.querySelector(\'output\').textContent=\'clicked\'">Go</button><output>ready</output><script>document.body.dataset.rendered="yes"</script></body></html>'
            else: raw = b'<html><head><title>free</title></head><body>synthetic source</body></html>'
            self.send_response(200); self.send_header('Content-Type', 'text/html; charset=utf-8'); self.send_header('ETag', '"v1"'); self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True); worker.start()
    origin = 'http://127.0.0.1:' + str(server.server_port)
    try: yield origin
    finally: server.shutdown(); worker.join(timeout=5); server.server_close()


def configured(pid, identity, config):
    providers.configure(pid, identity, {'mode': 'free', 'config': config, 'expected_revision': 0})


def test_local_file_approval_and_escape_rejection(client, tmp_path):
    pid = project(client); folder = tmp_path/'approved'; folder.mkdir(); (folder/'material.txt').write_text('actual file')
    configured(pid, 'M01', {'approved_roots': {'root': str(folder)}})
    result = providers.execute(pid, 'M01', {'approved_root_id': 'root'})
    assert base64.b64decode(result['files'][0]['content_base64']) == b'actual file'
    from fastapi import HTTPException
    with pytest.raises(HTTPException): providers.execute(pid, 'M01', {'approved_root_id': 'root', 'glob': '../*'})


def test_webdav_snapshots_standard_candidates_and_real_metadata_differences(client):
    pid = project(client)
    reference = reference_service.save(pid, {'title': 'Old metadata', 'doi': '10.1234/test'})
    with peer() as origin:
        common = {'allowed_origins': [origin], 'allow_private': True}
        configured(pid, 'M02', {**common, 'url': origin+'/file', 'connection_id': 'dav', 'folder_scope': 'research'})
        value = providers.execute(pid, 'M02', {'connection_ref': 'dav', 'folder_scope': 'research', 'file_version': '"v1"'})
        assert value['files'][0]['version'] == '"v1"'
        configured(pid, 'M03', {**common, 'url': origin+'/file'})
        assert providers.execute(pid, 'M03', {'approved_origin': origin})['locator']['kind'] == 'http_snapshot'
        configured(pid, 'M06', {**common, 'url': origin+'/standard', 'filename': 'standard.txt'})
        value = providers.execute(pid, 'M06', {'issuer_scope': 'university'})
        assert len(value['rule_candidates']) == 2
        configured(pid, 'M11', {**common, 'url': origin})
        value = providers.execute(pid, 'M11', {'reference_ref': resource_refs.make(pid, 'reference', reference['id'])})
        assert any(item['field'] == 'title' and item['after'] == 'Actual metadata' for item in value['differences'])
        configured(pid, 'M10', {**common, 'url': origin+'/alex'})
        value = providers.execute(pid, 'M10', {'seed_reference_ref': resource_refs.make(pid, 'reference', reference['id']), 'direction': 'citing', 'depth': 2})
        assert len(value['relations']) == 2 and value['relations'][1]['depth'] == 2
        configured(pid, 'M13', {**common, 'url': origin+'/zotero', 'library_scope': 'local'})
        assert providers.execute(pid, 'M13', {'library_scope': 'local', 'collection_id': 'C1'})['collections'] == [{'id': 'C1'}]


def test_pdf_text_and_ooxml_table_candidates_use_bundled_free_engines(client):
    from reportlab.pdfgen import canvas
    from docx import Document
    pid = project(client); stream = io.BytesIO(); pdf = canvas.Canvas(stream); pdf.drawString(50, 700, 'Actual PDF text'); pdf.save()
    def upload(name, raw):
        response = client.post(f'/api/v1/projects/{pid}/files', files={'file': (name, raw)}, data={'role': 'research'})
        assert response.status_code == 200, response.text
        return resource_refs.make(pid, 'file', response.json()['file']['id'])
    result = providers.execute(pid, 'M04', {'file_ref': upload('text.pdf', stream.getvalue()), 'parse_options': {'ocr': False}})
    assert 'Actual PDF text' in result['pages'][0]['blocks'][0]['text']
    document = Document(); document.add_paragraph('Actual OOXML'); table = document.add_table(rows=2, cols=2); table.cell(0, 0).text = 'Header'
    stream = io.BytesIO(); document.save(stream)
    result = providers.execute(pid, 'M05', {'file_ref': upload('table.docx', stream.getvalue()), 'conversion_kind': 'extract_objects'})
    assert result['continuation_candidates'][0]['rows'] == 2


def test_symbolic_calculation_never_executes_code(client):
    from fastapi import HTTPException
    pid = project(client)
    result = providers.execute(pid, 'M28', {'expression': 'x**2 + 2*x', 'operation': 'differentiate'})
    assert result['result']['coefficients'] == {'0': 2, '1': 2}
    result = providers.execute(pid, 'M28', {'expression': 'x**2-4', 'operation': 'solve'})
    assert result['result']['real_roots'] == [-2, 2]
    with pytest.raises(HTTPException): providers.execute(pid, 'M28', {'expression': '__import__("os")', 'operation': 'simplify'})
    result = providers.execute(pid, 'M28', {'expression': 'force/mass', 'operation': 'check_units', 'units': {'force': 'N', 'mass': 'kg'}, 'formula_ref': {'expected_unit': 'm/s**2'}})
    assert result['result']['matches_expected'] is True and result['reproduction']['dimensional_analysis_performed']
    with pytest.raises(HTTPException): providers.execute(pid, 'M28', {'expression': 'x+t', 'operation': 'dimensions', 'units': {'x': 'm', 't': 's'}})


def test_real_chromium_dynamic_snapshot_registered_interaction_and_local_webpage(client):
    from app import research_records
    pid = project(client)
    with peer() as origin:
        common = {'allowed_origins': [origin], 'allow_private': True}
        configured(pid, 'M03', {**common, 'url': origin+'/dynamic'})
        value = providers.execute(pid, 'M03', {'approved_origin': origin, 'capture_mode': 'rendered'})
        assert b'data-rendered="yes"' in base64.b64decode(value['files'][0]['content_base64'])
        configured(pid, 'M37', {**common, 'scenarios': {'click': {'url': origin+'/dynamic', 'actions': [{'type': 'click', 'selector': '#go'}]}}})
        value = providers.execute(pid, 'M37', {'approved_origin': origin, 'scenario_id': 'click', 'expected_checks': [{'kind': 'text', 'text': 'clicked'}]})
        assert all(c['passed'] for c in value['checks']) and value['steps'][0]['completed']
    from app import reading_service
    original = file(client, pid, 'Local webpage source')
    view = reading_service.document(pid, original['id'])
    row = research_records.save(pid, 'webpage', {'title': '本地合成页面', 'parse_id': view['parse_id'], 'html': '<html><body>actual local webpage</body></html>'}, owner=original['id'])
    value = providers.execute(pid, 'M53', {'webpage_ref': resource_refs.make(pid, 'webpage', row['id']), 'checks': [{'kind': 'text', 'text': 'actual local webpage'}]})
    assert all(c['passed'] for c in value['checks']) and base64.b64decode(value['screenshots'][0]['content_base64']).startswith(b'\x89PNG')
