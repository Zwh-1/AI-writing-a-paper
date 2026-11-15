import base64
from pathlib import Path

import pytest
from fastapi import HTTPException

from app import csv_reading, db, documents, parsers, rule_review_runtime, security, synchronization
from test_workbench import client, project


def test_project_patch_validation_does_not_leave_partial_updates(client):
    pid = project(client, '原始标题')
    before = db.one('SELECT COUNT(*) AS n FROM project_revisions WHERE project_id=?', (pid,))['n']

    response = client.patch(f'/api/v1/projects/{pid}', json={'title': '不应保存', 'budget': -1})

    assert response.status_code == 422
    assert db.one('SELECT title FROM projects WHERE id=?', (pid,))['title'] == '原始标题'
    assert db.one('SELECT COUNT(*) AS n FROM project_revisions WHERE project_id=?', (pid,))['n'] == before


def test_project_and_section_inputs_reject_invalid_fields(client):
    assert client.post('/api/v1/projects', json={'title': ' ', 'target_words': 1000}).status_code == 422
    pid = project(client)
    assert client.post(f'/api/v1/projects/{pid}/sections', json={'title': '', 'kind': 'anything'}).status_code == 422


def test_invalid_document_structure_returns_validation_error(client):
    pid = project(client)
    sid = client.post(f'/api/v1/projects/{pid}/sections', json={'title': '章节', 'kind': 'body'}).json()['id']

    response = client.put(f'/api/v1/sections/{sid}/content', json={'document': {'type': 'doc', 'content': 'invalid'}})

    assert response.status_code == 422
    assert response.json()['detail']['code'] == 'INVALID_DOCUMENT'


def test_csv_reader_shares_gb18030_and_semicolon_detection(tmp_path):
    path = tmp_path / 'observations.csv'
    path.write_bytes('组别;得分\n甲组;10\n乙组;20\n'.encode('gb18030'))

    frame, options = csv_reading.read_frame(path)

    assert options['encoding'] == 'gb18030'
    assert options['delimiter'] == ';'
    assert list(frame.columns) == ['组别', '得分']
    assert frame['组别'].tolist() == ['甲组', '乙组']


def test_csv_import_statistics_and_chart_reuse_persisted_dialect(client, monkeypatch):
    from app import advanced_statistics, statistical_charts
    pid = project(client)
    source, _ = parsers.register_file(pid, '实验.csv', '组别;得分\n甲;10\n乙;20\n丙;30\n'.encode('gb18030'))
    parsers.parse_file(source['id'])
    options = db.setting('csv_reading:' + pid)[source['sha256']]
    assert options['encoding'] == 'gb18030' and options['delimiter'] == ';'
    assert options['source_sha256'] == source['sha256']
    assert '甲' in db.one('SELECT text FROM pages WHERE file_id=?', (source['id'],))['text']

    # Import has already selected a dialect: consumers must reuse it without sniffing.
    monkeypatch.setattr(csv_reading.csv.Sniffer, 'sniff', lambda *a, **kw: pytest.fail('CSV dialect was detected again'))
    result = advanced_statistics.analyze(pid, {'file_id': source['id'], 'columns': ['得分'], 'method': 'bootstrap_mean', 'iterations': 100})
    assert result['csv_options'] == options and result['mean'] == 20
    chart = statistical_charts.create(pid, {'file_id': source['id'], 'column': '得分', 'kind': 'histogram'})
    recipe = db.loads(security.safe_object(chart['metadata']['recipe_sha256']).read_text(encoding='utf-8'))
    assert recipe['csv_options'] == options
    assert [row['y'] for row in recipe['rows']] == [10, 20, 30]

    from app import knowledge_transfer
    bundle = knowledge_transfer.export(pid)
    restored = knowledge_transfer.restore(Path(bundle['path']).read_bytes(), {'mode': 'fork', 'expected_sha256': bundle['sha256']})
    assert not restored['foreign_key_errors']
    assert db.setting('csv_reading:' + restored['project_id'])[source['sha256']] == options


def test_csv_rejects_dialect_from_different_original(client):
    pid = project(client)
    source, _ = parsers.register_file(pid, 'observations.csv', b'value;score\n1;10\n2;20\n')
    _, options = csv_reading.decode_csv(b'value;score\n1;99\n2;20\n')
    with pytest.raises(ValueError, match='哈希'):
        csv_reading.read_registered_frame(source, options)
    assert not db.setting('csv_reading:' + pid, {})


def test_rule_request_config_never_combines_disabled_thinking_with_reasoning_effort():
    configuration = {'thinking_enabled': False, 'reasoning_effort': 'low', 'max_output_tokens': 4096}

    for primary in (True, False):
        request = rule_review_runtime.request_config(configuration, 2048, primary)
        assert request['thinking_enabled'] is False
        assert 'reasoning_effort' not in request
        assert request['max_output_tokens'] == 2048


def test_duplicate_upload_tightens_permission_and_never_widens_it(client):
    pid = project(client)
    original, _ = parsers.register_file(pid, 'privacy.txt', '权限回归检查'.encode(), egress='allowed')
    parsers.parse_file(original['id'])
    tightened, created = parsers.register_file(pid, 'privacy.txt', '权限回归检查'.encode(), egress='local_only')

    assert not created and tightened['id'] == original['id']
    assert tightened['egress'] == 'local_only'
    assert parsers.search(pid, '权限', remote=True) == []
    repeated, _ = parsers.register_file(pid, 'privacy.txt', '权限回归检查'.encode(), egress='allowed')
    assert repeated['egress'] == 'local_only'


@pytest.mark.parametrize('remote_text', ['原文', '远端修改'])
def test_three_way_merge_preserves_local_deletion(remote_text):
    def paragraph(identity, text):
        return {'type': 'paragraph', 'attrs': {'nodeId': identity}, 'content': [{'type': 'text', 'text': text}]}
    base = {'type': 'doc', 'content': [paragraph('a', '待删除'), paragraph('b', '原文')]}
    local = {'type': 'doc', 'content': [paragraph('b', '原文')]}
    remote = {'type': 'doc', 'content': [paragraph('a', '待删除'), paragraph('b', remote_text)]}

    merged = synchronization.three_way(base, local, remote)

    assert [node['attrs']['nodeId'] for node in merged['content']] == ['b']
    assert documents.plain(merged) == remote_text


@pytest.mark.parametrize('body', [
    {'title': ''}, {'paper_type': 'anything'}, {'brief': 'invalid'},
    {'archived': 2}, {'target_words': None}, {'budget': None},
])
def test_invalid_project_patch_preserves_stored_fields(client, body):
    pid = project(client)
    before = db.one('SELECT * FROM projects WHERE id=?', (pid,))

    assert client.patch(f'/api/v1/projects/{pid}', json=body).status_code == 422
    assert db.one('SELECT * FROM projects WHERE id=?', (pid,)) == before


@pytest.mark.parametrize('body', [{'title': ''}, {'target_words': -1}, {'kind': 'anything'}])
def test_invalid_section_patch_preserves_stored_fields(client, body):
    pid = project(client)
    sid = client.post(f'/api/v1/projects/{pid}/sections', json={'title': '章节'}).json()['id']
    before = db.one('SELECT * FROM sections WHERE id=?', (sid,))

    assert client.patch(f'/api/v1/sections/{sid}', json=body).status_code == 422
    assert db.one('SELECT * FROM sections WHERE id=?', (sid,)) == before


@pytest.mark.parametrize('body', [{}, {'document': None}, {'document': {'type': 'doc', 'content': [None]}}])
def test_missing_or_nested_invalid_document_does_not_create_revision(client, body):
    pid = project(client)
    sid = client.post(f'/api/v1/projects/{pid}/sections', json={'title': '章节'}).json()['id']

    assert client.put(f'/api/v2/sections/{sid}/content', json=body).status_code == 422
    assert not db.rows('SELECT id FROM revisions WHERE section_id=?', (sid,))


def test_repeated_cited_markdown_exports_include_chapter_and_footnotes(client):
    from app import config, export_service
    pid = project(client)
    sid = client.post(f'/api/v1/projects/{pid}/sections', json={'title': '带引文章节'}).json()['id']
    reference = client.post(f'/api/v1/projects/{pid}/references', json={
        'metadata': {'title': '回归参考文献', 'authors': ['测试作者'], 'year': 2026},
    }).json()['id']
    document = {'type': 'doc', 'content': [{'type': 'paragraph', 'content': [
        {'type': 'text', 'text': '带引用的正文。'},
        {'type': 'citation', 'attrs': {'citationId': reference}},
        {'type': 'footnote', 'attrs': {'noteText': '需要保留的脚注'}},
    ]}]}
    saved = client.put(f'/api/v1/sections/{sid}/content', json={'document': document})
    assert saved.status_code == 200, saved.text

    export_ids = []
    for _ in range(2):
        result = export_service.generate(pid, {'format': 'markdown', 'mode': 'draft'})
        export_ids.append(result['export_id'])
        rendered = (config.DATA / 'exports' / result['export_id'] / 'document.md').read_text(encoding='utf-8')
        assert '## 带引文章节' in rendered
        assert '带引用的正文。' in rendered and '需要保留的脚注' in rendered
        assert '回归参考文献' in rendered and '## 参考文献' in rendered
    assert len(set(export_ids)) == 2 and reference not in export_ids


@pytest.mark.parametrize('payload,mime,name,valid', [
    (b'<svg xmlns="http://www.w3.org/2000/svg"/>', 'image/svg+xml', 'external.svg', False),
    (b'not an image', 'image/png', 'broken.png', False),
    (None, 'image/png', 'valid.png', True),
])
def test_mcp_asset_format_is_checked_before_preview(client, monkeypatch, payload, mime, name, valid):
    import io
    from PIL import Image
    from app.mcp_integration import adapters, domains, executor, jobs
    pid = project(client)
    if payload is None:
        stream = io.BytesIO()
        Image.new('RGB', (128, 128), 'white').save(stream, 'PNG')
        payload = stream.getvalue()
    normalized = adapters.normalize('M30', {
        'files': [{'name': name, 'mime_type': mime, 'content_base64': base64.b64encode(payload).decode()}],
        'request': {}, 'model': 'test', 'alignment': {},
    }, {'content': []}, 1024 * 1024)
    call = {'id': 'test-call', 'state': 'completed', 'outcome': 'succeeded', 'result_id': 'test-result', 'result': normalized}
    monkeypatch.setattr(executor, 'authorized_result', lambda *_: call)
    monkeypatch.setattr(jobs, 'domain_call', lambda _, value: value)

    if valid:
        assert domains.preview(pid, call['id'], 'asset')['kind'] == 'asset'
    else:
        with pytest.raises(HTTPException) as caught:
            domains.preview(pid, call['id'], 'asset')
        assert caught.value.status_code == 415
    assert not db.rows('SELECT id FROM artifacts WHERE project_id=?', (pid,))
