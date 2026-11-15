"""Document/runtime failures stay actionable and never masquerade as readiness."""
import io
import subprocess
import zipfile

import httpx
import pytest
from docx import Document

from test_workbench import client, project, file
from app import db, parsers, security, tasks
from app import parsing_service as parsing, execution_service as execution, office_renderer
from app import research_records as store


def transport(monkeypatch, module, handler):
    monkeypatch.setattr(module, 'http_client', lambda *args, **kwargs: httpx.Client(transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize('failure', ['connection', 'timeout', 'credential', 'bad_json', 'missing_tools'])
def test_parsing_health_returns_actionable_unavailable_state(client, monkeypatch, failure):
    pid = project(client)

    def handle(request):
        if failure == 'connection':
            raise httpx.ConnectError('connection refused', request=request)
        if failure == 'timeout':
            raise httpx.ReadTimeout('timed out', request=request)
        if failure == 'credential':
            return httpx.Response(401)
        if failure == 'bad_json':
            return httpx.Response(200, text='<html>wrong service</html>')
        return httpx.Response(200, json={'ready': False, 'layout_available': False})

    transport(monkeypatch, parsing, handle)
    response = client.get(f'/api/v1/projects/{pid}/studio/parsing/health')
    assert response.status_code == 200
    assert response.json()['ready'] is False and response.json()['message']


@pytest.mark.parametrize('extension', ['pptx', 'docx'])
def test_office_parse_uploads_converted_pdf_and_keeps_original_identity(client, monkeypatch, extension):
    pid = project(client)
    if extension == 'docx':
        document = Document()
        document.add_paragraph('Source paragraph')
    else:
        document = None
    output = io.BytesIO()
    if document is not None:
        document.save(output)
    else:
        with zipfile.ZipFile(output, 'w') as archive:
            archive.writestr('ppt/presentation.xml', '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"/>')
    original, _ = parsers.register_file(pid, 'original.' + extension, output.getvalue(), 'research')
    raw = b'%PDF-1.7\nconverted document'
    rendered = []

    def render(row):
        rendered.append(row['sha256'])
        (security.DATA / 'previews' / (row['sha256'] + '-office.pdf')).write_bytes(raw)
        return {'actual_pdf_pages': 1}

    monkeypatch.setattr(office_renderer, 'render_file', render)
    seen = []

    def handle(request):
        seen.append(request)
        assert b'filename="original.pdf"' in request.content and raw in request.content
        assert output.getvalue() not in request.content
        return httpx.Response(200, json={'blocks': [{'text': 'Recognized text', 'page': 1}]})

    transport(monkeypatch, parsing, handle)
    task = tasks.enqueue(pid, 'studio', {'action': 'parse', 'file_id': original['id']})
    result = parsing.parse(task, {'file_id': original['id']})
    assert rendered == [original['sha256']] and len(seen) == 1
    assert result['owner_id'] == original['id']
    assert result['data']['file_hash'] == original['sha256']
    assert result['data']['status'] == 'completed' and not result['data']['human_reviewed']
    assert security.safe_object(original['sha256']).read_bytes() == output.getvalue()


def test_unsupported_advanced_parse_is_rejected_before_queueing(client):
    pid = project(client)
    original = file(client, pid, 'Native text document')
    count = len(db.rows('SELECT id FROM tasks'))
    response = client.post(f'/api/v1/projects/{pid}/studio/parsing/{original["id"]}', json={})
    assert response.status_code == 422 and 'PDF' in response.json()['detail']
    assert len(db.rows('SELECT id FROM tasks')) == count


def test_office_conversion_rechecks_remote_permission_before_upload(client, monkeypatch):
    pid = project(client)
    document = Document()
    document.add_paragraph('Private source')
    output = io.BytesIO()
    document.save(output)
    original, _ = parsers.register_file(pid, 'private.docx', output.getvalue())
    parsing.settings(pid, {'provider': 'surya-modal', 'providers': {'surya-modal': {'url': 'https://parse.example'}}})

    def render(row):
        (security.DATA / 'previews' / (row['sha256'] + '-office.pdf')).write_bytes(b'%PDF-1.7\nsource')
        db.execute("UPDATE files SET egress='local_only' WHERE id=?", (row['id'],))

    monkeypatch.setattr(office_renderer, 'render_file', render)
    monkeypatch.setattr(parsing, 'http_client', lambda *a, **k: pytest.fail('Revoked document must not be uploaded'))
    task = tasks.enqueue(pid, 'studio', {'action': 'parse', 'file_id': original['id']})
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        parsing.parse(task, {'file_id': original['id']})


def test_parse_failure_updates_result_and_retry_queries_saved_job(client, monkeypatch):
    pid = project(client)
    original = file(client, pid, 'Source document')
    db.execute("UPDATE files SET extension='.pdf',name='source.pdf' WHERE id=?", (original['id'],))
    original['sha256'] = security.put_blob(b'%PDF-1.7\nsource')
    db.execute('UPDATE files SET sha256=? WHERE id=?', (original['sha256'], original['id']))
    task = tasks.enqueue(pid, 'studio', {'action': 'parse', 'file_id': original['id']})
    posts = []

    def failing(request):
        if request.method == 'POST':
            posts.append(request)
            return httpx.Response(200, json={'job_id': 'persisted-job'})
        raise httpx.ConnectError('disconnected', request=request)

    transport(monkeypatch, parsing, failing)
    with pytest.raises(httpx.ConnectError):
        parsing.parse(task, {'file_id': original['id']})
    record = store.list_records(pid, 'parse_result', original['id'])[0]
    assert record['data']['status'] == 'failed' and record['data']['job_id'] == 'persisted-job'

    def recovered(request):
        assert request.method == 'GET'
        return httpx.Response(200, json={'status': 'completed', 'result': {'blocks': [{'text': 'Recovered text'}]}})

    transport(monkeypatch, parsing, recovered)
    result = parsing.parse(task, {'file_id': original['id']})
    assert result['id'] == record['id'] and result['data']['status'] == 'completed'
    assert len(posts) == 1


@pytest.mark.parametrize('engine,image,exists,expected', [
    (False, None, False, False), (True, None, False, False),
    (True, 'sha256:fixed', False, False), (True, 'sha256:fixed', True, True),
])
def test_execution_health_checks_engine_and_actual_pinned_image(client, monkeypatch, engine, image, exists, expected):
    pid = project(client)
    db.set_setting('studio_execution_image', image)
    monkeypatch.setattr(execution.controlled, 'capabilities', lambda: {'docker_cli': True, 'docker_engine': engine})
    monkeypatch.setattr(execution.controlled, 'docker_cli', lambda: 'docker')
    monkeypatch.setattr(execution.subprocess, 'run', lambda *a, **k: subprocess.CompletedProcess(a, 0 if exists else 1, (image or '').encode(), b''))
    result = execution.health(pid)
    assert result['ready'] is expected and result['image_ready'] is expected and result['message']


def test_remote_execution_health_does_not_confuse_engine_with_image_readiness(client, monkeypatch):
    pid = project(client)
    execution.settings(pid, {'provider': 'remote-http', 'url': 'http://127.0.0.1:8998'})
    transport(monkeypatch, execution, lambda request: httpx.Response(200, json={'ready': True, 'image_ready': False}))
    assert execution.health(pid)['ready'] is False
    transport(monkeypatch, execution, lambda request: httpx.Response(401))
    result = execution.health(pid)
    assert result['ready'] is False and '凭证' in result['message']


def test_plotting_never_uses_basic_python_image_without_matplotlib(client, monkeypatch):
    pid = project(client)
    db.set_setting('sandbox_image', 'sha256:basic-python')
    monkeypatch.setattr(execution.controlled, 'docker_cli', lambda: 'docker')
    monkeypatch.setattr(execution.controlled, 'capabilities', lambda: {'docker_engine': True})
    with pytest.raises(ValueError, match='准备隔离绘图镜像'):
        execution.local({'project_id': pid}, 'print(1)', 1, [], {})


def test_remote_mode_cannot_build_an_unrelated_local_image(client):
    pid = project(client)
    execution.settings(pid, {'provider': 'remote-http', 'url': 'http://127.0.0.1:8998'})
    with pytest.raises(ValueError, match='远端'):
        execution.install({'project_id': pid})
