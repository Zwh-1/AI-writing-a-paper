"""Settings capabilities must reach real project inputs and downstream consumers."""
import base64
import io
import json

import httpx
import pytest
from PIL import Image
from reportlab.pdfgen import canvas

from test_workbench import client, project, file, section
from task_test_helpers import dispatch_claimed
from app import db, tasks, security, parsers, material_summary, content_view
from app import parsing_service as parsing, execution_service as execution
from app import knowledge_units, rule_pipeline, rules, writing_retrieval, model_install
from app import resource_refs, asset_service, research_records


def pdf_bytes(pages=1,text="Native source text"):
    output = io.BytesIO()
    document = canvas.Canvas(output)
    for _ in range(pages):
        document.drawString(30,700,text);document.showPage()
    document.save()
    return output.getvalue()


def physical_original(pid,text='Native incomplete paragraph',role='research',pages=2):
    original,_=parsers.register_file(pid,'physical-'+db.uid()+'.pdf',pdf_bytes(pages,text),role)
    parsers.parse_file(original['id'],native_only=True)
    return db.one('SELECT * FROM files WHERE id=?',(original['id'],))


def result(pid, original, texts):
    task = tasks.enqueue(pid, 'studio', {'action': 'parse', 'file_id': original['id']})
    return parsing.save_result(task, original, 'surya-local', {
        'blocks': [{'page': index, 'text': text, 'bbox': [0, 0, 100, 40]} for index, text in enumerate(texts, 1)]
    }, None)


def test_upload_advanced_parser_reaches_service_and_waits_for_adoption(client, monkeypatch):
    pid = project(client)
    monkeypatch.setattr(tasks, 'model_call', lambda *a, **k: pytest.fail('No paid calls'))
    requests = []

    def handle(request):
        requests.append(request)
        assert b'%PDF-' in request.content
        return httpx.Response(200, json={'blocks': [{'page': 1, 'text': 'Advanced recognized source'}]})

    monkeypatch.setattr(parsing, 'http_client', lambda *a, **k: httpx.Client(transport=httpx.MockTransport(handle)))
    raw = pdf_bytes()
    response = client.post(f'/api/v1/projects/{pid}/files', files={'file': ('source.pdf', raw, 'application/pdf')},
                           data={'role': 'research', 'advanced_parsing': 'true'})
    assert response.status_code == 200, response.text
    uploaded = response.json()
    value = dispatch_claimed(uploaded['task'])
    assert len(requests) == 1 and value['requires_adoption']
    record = research_records.get(pid, value['advanced_result_id'])
    assert record['owner_id'] == uploaded['file']['id']
    assert not db.one('SELECT * FROM knowledge_heads WHERE file_id=?', (uploaded['file']['id'],))
    assert not db.rows("SELECT id FROM tasks WHERE kind IN ('material_summary','write','extract_rules','evidence_knowledge_build')")
    preview = parsing.result_preview(pid, record['id'])
    assert not preview['adopted'] and preview['blocks'][0]['text'] == 'Advanced recognized source'
    parsing.adopt(pid, record['id'], record['revision'])
    assert parsing.result_preview(pid, record['id'])['adopted']
    # Selecting advanced parsing for an existing ready upload must still enqueue it.
    duplicate = client.post(f'/api/v1/projects/{pid}/files', files={'file': ('source.pdf', raw, 'application/pdf')},
                            data={'advanced_parsing': 'true'}).json()
    assert duplicate['file']['id'] == uploaded['file']['id'] and duplicate['task']


def test_adopted_layout_drives_summary_and_writing_evidence(client, monkeypatch):
    pid = project(client)
    sid = section(client, pid)
    original = physical_original(pid,'Native incomplete paragraph')
    old_summary = material_summary.source(original['id'])[2]
    record = result(pid, original, ['Zirconium sample measured twelve observations.', 'The method only covers a laboratory setting.'])
    adopted = parsing.adopt(pid, record['id'], record['revision'])
    _, pages, fingerprint = material_summary.source(original['id'])
    assert fingerprint != old_summary
    assert [p['text'] for p in pages] == ['Zirconium sample measured twelve observations.', 'The method only covers a laboratory setting.']
    assert all(p['content_parse_id'] == adopted['parse_id'] for p in pages)
    monkeypatch.setattr(model_install, 'status', lambda name: {'ready': False})
    hits = writing_retrieval.search(pid, sid, 'Zirconium', channels=['literature'], remote=False)
    assert hits['items'], hits
    bundle = writing_retrieval.read(pid, sid, hits['items'], 'Zirconium', remote=False)
    assert bundle['primary_evidence']
    assert 'twelve observations' in db.dumps(bundle['primary_evidence'])
    assert 'Native incomplete paragraph' not in db.dumps(bundle['primary_evidence'])
    assert knowledge_units.parse_current(db.one('SELECT * FROM knowledge_parses WHERE id=?', (adopted['parse_id'],)))


def test_adopted_rules_supersede_native_and_historical_sources_without_deletion(client):
    pid = project(client)
    original = physical_original(pid,'Native reference requirement',role='rules')
    native = db.rows('SELECT * FROM sources WHERE file_id=?', (original['id'],))
    first = result(pid, original, ['参考文献必须不少于二十篇。', '摘要必须明确说明研究方法。'])
    parsed = parsing.adopt(pid, first['id'], first['revision'])
    scoped = rule_pipeline.source_scope(pid)
    assert len(scoped) == 2 and all(s['method'] == 'advanced_layout' for s in scoped)
    from app.rule_source_context import requires_original_comparison, model_context
    assert all(requires_original_comparison(s) and s['page_text'] == s['text'] for s in scoped)
    assert scoped[0]['text'] in model_context({'project_id': pid}, scoped[0])[1]
    assert '十篇。' not in ''.join(s['text'].replace('二十篇。', '') for s in scoped)
    assert rules.extract(pid)['added'] == 2
    assert {r['source_id'] for r in db.rows('SELECT source_id FROM rules WHERE project_id=?', (pid,))} == {s['id'] for s in scoped}
    assert parsing.adopt(pid, first['id'], first['revision'])['unchanged']
    assert len(db.rows("SELECT * FROM sources WHERE method='advanced_layout'")) == 2
    assert knowledge_units.parse_current(db.one('SELECT * FROM knowledge_parses WHERE id=?', (parsed['parse_id'],)))
    second = result(pid, original, ['参考文献必须不少于三十篇。','本页仅提供补充说明。'])
    parsing.adopt(pid, second['id'], second['revision'])
    assert [s['text'] for s in rule_pipeline.source_scope(pid)] == ['参考文献必须不少于三十篇。','本页仅提供补充说明。']
    assert all(db.one('SELECT id FROM sources WHERE id=?', (s['id'],)) for s in native + scoped)
    assert not parsing.result_preview(pid, first['id'])['adopted']
    assert parsing.result_preview(pid, second['id'])['adopted']


def test_old_adopted_rule_layout_can_be_migrated_and_native_changes_invalidate_it(client):
    pid = project(client)
    original = file(client, pid, 'Original rules', role='rules')
    record = result(pid, original, ['摘要必须说明研究方法。'])
    adopted = parsing.adopt(pid, record['id'], record['revision'])
    db.execute("DELETE FROM sources WHERE method='advanced_layout'")
    assert not parsing.result_preview(pid, record['id'])['adopted']
    assert parsing.adopt(pid, record['id'], record['revision'])['parse_id'] == adopted['parse_id']
    assert parsing.result_preview(pid, record['id'])['adopted']
    db.execute('UPDATE pages SET text=? WHERE file_id=?', ('Corrected native rules', original['id']))
    assert not parsing.result_preview(pid, record['id'])['adopted']
    assert all(s['method'] != 'advanced_layout' for s in rule_pipeline.source_scope(pid))


def test_parse_preview_enforces_scope_pagination_and_revision(client):
    pid = project(client)
    original = physical_original(pid)
    record = result(pid, original, ['Page one', 'Page two'])
    prefix = f'/api/v2/projects/{pid}/parsing/results/{record["id"]}'
    preview = client.get(prefix, params={'offset': 1, 'limit': 1})
    assert preview.status_code == 200, preview.text
    assert preview.json()['data']['blocks'][0]['text'] == 'Page two'
    assert client.get(prefix, params={'limit': 51}).status_code == 422
    other = project(client, 'Other')
    assert client.get(f'/api/v2/projects/{other}/parsing/results/{record["id"]}').status_code == 404
    assert client.post(prefix + '/adopt', json={'revision': 99}).status_code == 409


def test_python_project_inputs_and_target_section_survive_archiving_and_insertion(client, monkeypatch):
    pid = project(client)
    sid = section(client, pid)
    uploaded = client.post(f'/api/v1/projects/{pid}/files', files={'file': ('measurements.csv', b'value\n2\n4\n', 'text/csv')}, data={'role': 'data'}).json()['file']
    source = resource_refs.make(pid, 'file', uploaded['id'])
    execution.settings(pid, {'provider': 'remote-http', 'url': 'http://127.0.0.1:8998'})
    output = io.BytesIO()
    Image.new('RGB', (100, 80), 'white').save(output, format='PNG')
    code = 'print("Analyze the selected project CSV")'

    def handle(request):
        payload = json.loads(request.content)
        assert payload['code'] == code
        inputs = {item['name']: base64.b64decode(item['content_base64']) for item in payload['files']}
        manifest = json.loads(inputs['products.json'])
        assert manifest['products'][0]['source_ref'] == source
        assert inputs[manifest['products'][0]['filename']] == b'value\n2\n4\n'
        return httpx.Response(200, json={'exit_code': 0, 'stdout': 'mean=3', 'images': [{'name': 'analysis.png', 'content_base64': base64.b64encode(output.getvalue()).decode()}]})

    monkeypatch.setattr(execution, 'http_client', lambda *a, **k: httpx.Client(transport=httpx.MockTransport(handle)))
    response = client.post(f'/api/v1/projects/{pid}/studio/execution', json={'code': code, 'product_refs': [source], 'section_id': sid})
    assert response.status_code == 200, response.text
    value = dispatch_claimed(response.json())
    asset = asset_service.get(pid, value['artifacts'][0]['artifact_id'])
    metadata = asset['metadata']
    assert metadata['source_refs'] == [source]
    assert metadata['related_section_ids'] == [sid] and metadata['target_section_id'] == sid
    assert security.safe_object(metadata['code_blob_sha256']).read_text() == code
    document = {'type': 'doc', 'content': [{'type': 'figure', 'attrs': {'artifactId': asset['id'], 'assetVersionId': asset['asset_version_id'], 'caption': 'Selected data analysis', 'nodeId': db.uid()}}]}
    inserted = client.put(f'/api/v1/sections/{sid}/content', json={'base_revision_id': None, 'document': document})
    assert inserted.status_code == 200, inserted.text
    assert asset['id'] in inserted.json()['document']
    other = section(client, project(client, 'Other'))
    count = len(db.rows('SELECT id FROM tasks'))
    assert client.post(f'/api/v1/projects/{pid}/studio/execution', json={'code': code, 'section_id': other}).status_code == 404
    assert len(db.rows('SELECT id FROM tasks')) == count
