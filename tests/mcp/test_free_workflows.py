"""Business behavior on real synthetic project records, without model accounts."""
import base64
import hashlib
import io
import json
import subprocess
from pathlib import Path

import pytest
from fastapi import HTTPException
from test_workbench import client, project, file, section, save
from test_free_sources import peer, configured
from test_free_suite import setup_free, call_business
from test_free_completion import storage, approved_write
from app import db, security, resource_refs, reference_service, research_records, reading_service, documents, tasks, config
from app.mcp_integration import providers, domains


def test_public_template_search_fulltext_and_status_have_actual_sources(client):
    pid = project(client); original = file(client, pid, 'Authorized full text')
    ref = reference_service.save(pid, {'title': 'Source paper', 'doi': '10.1234/test'}, original['id'])
    ref = resource_refs.make(pid, 'reference', ref['id'])
    with peer() as origin:
        common = {'allowed_origins': [origin], 'allow_private': True}
        configured(pid, 'M07', {**common, 'url': origin+'/standard', 'institution': 'Synthetic University'})
        value = providers.execute(pid, 'M07', {'institution': 'Synthetic University', 'template_kind': 'rules'})
        assert value['applicability']['matched'] and value['preview']['content_excerpt']
        configured(pid, 'M09', {**common, 'url': origin})
        value = providers.execute(pid, 'M09', {'research_question': 'Method', 'year_range': {'from': 2020, 'to': 2026}})
        assert value['items'][0]['title'] == 'Actual metadata'
        configured(pid, 'M41', {**common, 'url': origin})
        value = providers.execute(pid, 'M41', {'reference_refs': [ref], 'status_sources': ['crossref']})
        assert value['statuses'][0]['state'] == 'no_notice_in_selected_source'
    value = providers.execute(pid, 'M12', {'reference_ref': ref, 'allowed_access_profile': 'project_authorized'})
    assert base64.b64decode(value['files'][0]['content_base64']) == b'Authorized full text'
    with pytest.raises(HTTPException): providers.execute(pid, 'M12', {'reference_ref': ref, 'allowed_access_profile': 'bypass_paywall'})


def test_research_candidates_remain_extractive_and_exact_edit_uses_revision_gates(client):
    pid = project(client); original = file(client, pid, '研究条件与方法需要核对。'); sid = section(client, pid)
    revision = save(client, sid, '作者原始段落需要核对。').json()
    for identity, args, field in [
        ('M19', {'research_question': '研究条件'}, 'recommendations'),
        ('M20', {'questions': ['研究条件']}, 'sections'),
        ('M21', {'section_contract_ref': {}, 'gap_list': ['研究条件', 'nonexistent-ZZZ']}, 'materials'),
        ('M22', {'paper_task_ref': {}}, 'sections'),
        ('M24', {'conversation_ref': {}, 'question': '研究条件'}, 'answer'),
    ]:
        value = providers.execute(pid, identity, args)
        assert value[field]
    assert db.one('SELECT COUNT(*) n FROM generation_runs')['n'] == 0
    node = db.loads(revision['document'])['content'][0]['attrs']['nodeId']
    args = {'selection_ref': {'section_id': sid, 'base_revision_id': revision['id'], 'node_id': node, 'quote': '需要核对', 'replacement': '须核对原文'}, 'operation': 'replace_exact'}
    installed = setup_free(client, pid); call = call_business(pid, installed, 'M23', args, 'exact-edit')
    assert call['outcome'] == 'succeeded', call
    receipt = domains.import_result(pid, domains.preview(pid, call['id'], 'manuscript_candidate'))
    from app import assistant_context
    proposal = research_records.get(pid, receipt['objects'][0]['id'], 'proposal')
    assert documents.current(security.require_section(sid))['text'] == '作者原始段落需要核对。'
    db.execute('INSERT INTO locks VALUES(?,?)', (sid, node))
    with pytest.raises(HTTPException): assistant_context.adopt(pid, proposal['id'], proposal['revision'])
    db.execute('DELETE FROM locks WHERE section_id=?', (sid,))
    assistant_context.adopt(pid, proposal['id'], proposal['revision'])
    assert '须核对原文' in documents.current(security.require_section(sid))['text']


def test_annotations_adopt_into_reader_and_stats_query_real_csv(client):
    pid = project(client); original = file(client, pid, 'Actual annotated source.')
    view = reading_service.document(pid, original['id']); unit = view['units'][0]
    annotation = reading_service.annotate(pid, original['id'], {'unit_id': unit['id'], 'source_hash': unit['source_hash'], 'parse_id': view['parse_id'], 'start': 0, 'end': 6, 'quote': unit['text'][:6], 'color': 'yellow', 'note': 'Actual note'})
    installed = setup_free(client, pid)
    call = call_business(pid, installed, 'M25', {'notebook_scope': 'project', 'annotation_refs': [resource_refs.make(pid, 'annotation', annotation['id'])]}, 'reader')
    receipt = domains.import_result(pid, domains.preview(pid, call['id'], 'annotations'))
    assert receipt['objects'][0]['type'] == 'annotation'
    response = client.post(f'/api/v1/projects/{pid}/files', files={'file': ('data.csv', b'group,x\na,1\nb,3\na,5\n')}, data={'role': 'research'})
    ref = resource_refs.make(pid, 'file', response.json()['file']['id'])
    configured(pid, 'M32', {'dataset_scope': 'local', 'queries': {'by_group': {'file_ref': ref, 'filter_columns': ['group']}}})
    args = {'dataset_scope': 'local', 'approved_query_id': 'by_group', 'parameters': {'group': 'a'}}
    value = providers.execute(pid, 'M32', args)
    assert value['query_receipt']['matched_rows'] == 2
    assert b'b,3' not in base64.b64decode(value['files'][0]['content_base64'])
    with pytest.raises(HTTPException): providers.execute(pid, 'M32', {**args, 'parameters': {'unapproved': 'x'}})


def test_canvas_compute_run_ci_export_and_automation_are_real_records(client):
    from reportlab.pdfgen import canvas
    pid = project(client)
    scene = research_records.save(pid, 'canvas', {'title': 'Actual canvas', 'scene': {'elements': [{'id': 'node'}]}})
    value = providers.execute(pid, 'M31', {'format': 'json', 'scene_ref': {'id': scene['id']}})
    assert value['scenes'][0]['id'] == scene['id'] and value['editable']
    value = providers.execute(pid, 'M29', {'diagram_spec': {'nodes': [{'label': '<label>'}]}, 'render_format': 'svg'})
    assert b'&lt;label&gt;' in base64.b64decode(value['files'][0]['content_base64'])
    value = providers.execute(pid, 'M34', {'code_or_recipe_ref': {'operation': 'numeric_summary', 'values': [1, 3, 5]}, 'environment': {}})
    assert json.loads(value['stdout'])['mean'] == 3
    task = tasks.enqueue(pid, 'mcp_free_operation', {'business_id': 'M28', 'arguments': {'expression': '1+2', 'operation': 'evaluate'}})
    tasks.run_one(task['id'])
    value = providers.execute(pid, 'M33', {'run_ids': [task['id']]})
    assert value['runs'][0]['result']['result']['value'] == 3
    value = providers.execute(pid, 'M49', {'automation_task_ref': {'id': task['id']}, 'stage_policy': {}, 'limits': {}})
    assert value['coverage']['task_id'] == task['id'] and value['coverage']['observed_calls'] == 0
    receipt = file(client, pid, json.dumps({'commit': 'abc', 'repo_scope': 'repo', 'status': 'succeeded', 'logs': [{'message': 'actual synthetic CI run'}]}))
    configured(pid, 'M36', {'runs': {'run1': {'file_ref': resource_refs.make(pid, 'file', receipt['id'])}}})
    value = providers.execute(pid, 'M36', {'repo_scope': 'repo', 'commit_ref': 'abc', 'run_id': 'run1'})
    assert value['status'] == 'succeeded' and value['source_sha256'] == receipt['sha256']
    with pytest.raises(HTTPException): providers.execute(pid, 'M36', {'repo_scope': 'repo', 'commit_ref': 'wrong', 'run_id': 'run1'})
    stream = io.BytesIO(); pdf = canvas.Canvas(stream); pdf.drawString(50, 700, 'Actual ready export'); pdf.save()
    name = db.uid() + '.pdf'; (config.DATA/'exports'/name).write_bytes(stream.getvalue()); eid = db.uid()
    db.execute('INSERT INTO exports VALUES(?,?,?,?,?,?)', (eid, pid, '{}', name, 'ready', db.now()))
    value = providers.execute(pid, 'M42', {'frozen_export_ref': {'id': eid}, 'engine_profile': 'native', 'formats': ['pdf', 'png']})
    assert value['engine']['rendered_pages'] == 1 and len(value['files']) == 2


def test_rule_source_comparison_namespace_query_git_and_mentor_candidates(client, tmp_path):
    pid = project(client); originals = [file(client, pid, text) for text in ('First actual standard version.', 'Second actual standard version.')]
    sources = [db.one('SELECT id FROM sources WHERE file_id=?', (r['id'],)) for r in originals]
    refs = [resource_refs.make(pid, 'source', r['id']) for r in sources]
    value = providers.execute(pid, 'M08', {'conflict_ids': [], 'source_refs': refs})
    assert value['version_diffs'][0]['diff'] and value['explanations'][0]['decision'] == 'author_review_required'
    with pytest.raises(HTTPException): providers.execute(pid, 'M08', {'conflict_ids': ['nonexistent'], 'source_refs': refs})
    value = providers.execute(pid, 'M16', {'question': 'standard', 'namespace_scope': ['literature']})
    assert value['hits'][0]['namespace'] == 'literature' and value['read_scope'] == 'returned_previews_only'
    repo = tmp_path/'repo'; repo.mkdir(); (repo/'source.txt').write_text('Actual committed content')
    def git(*args): return subprocess.run(['git', '-C', str(repo), *args], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).stdout
    git('init'); git('add', 'source.txt'); git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@invalid', 'commit', '-m', 'fixture')
    sha = git('rev-parse', 'HEAD').decode().strip(); (repo/'source.txt').write_text('Uncommitted value')
    configured(pid, 'M35', {'repositories': {'repo': str(repo)}})
    value = providers.execute(pid, 'M35', {'repo_scope': 'repo', 'commit_ref': sha, 'paths': ['source.txt']})
    assert base64.b64decode(value['files'][0]['content_base64']) == b'Actual committed content'
    with pytest.raises(HTTPException): providers.execute(pid, 'M35', {'repo_scope': 'repo', 'commit_ref': sha, 'paths': ['../secret']})
    sid = section(client, pid); revision = save(client, sid, 'Actual mentor document').json()
    db.execute('INSERT INTO mentor_tasks VALUES(?,?,?,?,?,?,?)', (db.uid(), pid, sid, 'Actual mentor comment', 'open', '', db.now()))
    installed = setup_free(client, pid)
    call = call_business(pid, installed, 'M39', {'document_version': revision['id'], 'comment_scope': 'project'}, 'mentor')
    receipt = domains.import_result(pid, domains.preview(pid, call['id'], 'mentor_tasks'))
    assert receipt['objects'][0]['type'] == 'mentor_task'


def test_approved_export_upload_and_sync_preserve_remote_conflicts(client):
    pid = project(client); eid = db.uid(); name = db.uid() + '.txt'; (config.DATA/'exports'/name).write_bytes(b'Actual export')
    db.execute('INSERT INTO exports VALUES(?,?,?,?,?,?)', (eid, pid, '{}', name, 'ready', db.now()))
    with storage() as (origin, state):
        configured(pid, 'M45', {'url': origin+'/export', 'storage_scope': 'exports', 'allowed_origins': [origin], 'allow_private': True})
        installed = setup_free(client, pid)
        args = {'export_ref': {'id': eid}, 'target_scope': 'exports', 'intent_ref': 'explicit-preview'}
        call = approved_write(client, pid, installed, 'M45', args, 'export-once')
        assert call['outcome'] == 'succeeded' and state['raw'] == b'Actual export'
        conflict = approved_write(client, pid, installed, 'M45', args, 'export-conflict')
        assert conflict['outcome'] != 'succeeded' and state['puts'] == 1
    sid = section(client, pid); revision = save(client, sid, 'Current content').json()
    args = {'project_membership': {}, 'discussion_scope': 'project', 'intent': {'operation_id': 'sync1', 'section_id': sid, 'base_revision_id': revision['id'], 'document': documents.text_document('Synced candidate')}}
    call = approved_write(client, pid, installed, 'M46', args, 'sync-once')
    assert call['outcome'] == 'succeeded', call
    assert documents.current(security.require_section(sid))['text'] == 'Synced candidate'
    args['intent']['operation_id'] = 'sync2'
    conflict = approved_write(client, pid, installed, 'M46', args, 'sync-conflict')
    assert conflict['result']['domain_data']['change_candidates'][0]['result']['status_code'] == 409
    assert db.one('SELECT id FROM sync_conflicts WHERE project_id=?', (pid,))
