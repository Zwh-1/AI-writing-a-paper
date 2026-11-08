import base64
import hashlib
import threading
import time
from pathlib import Path

import pytest
from fastapi import HTTPException
from test_workbench import client, project, section, save, file
from app import db, tasks, resource_refs, documents
from app.mcp_integration import providers, server_access, server, domain_adoption, domains
from app.mcp_integration.stdio_transport import Frames, FrameTooLarge
from test_free_suite import setup_free, call_business


def test_frames_limit_precedes_json_parsing_and_handles_split_utf8():
    frames = Frames(8)
    assert list(frames.feed(b'{"a":')) == []
    assert list(frames.feed(b'1}\n{}\n')) == [b'{"a":1}', b'{}']
    assert list(frames.feed('汉'.encode()[:1])) == []
    assert list(frames.feed('汉'.encode()[1:] + b'\n')) == ['汉'.encode()]
    with pytest.raises(FrameTooLarge): list(Frames(8).feed(b'x' * 9))


def test_grant_identity_idempotency_revocation_and_project_isolation(client):
    pid = project(client); other = project(client, '另一个项目')
    grant = server_access.create_grant(pid, {'subject': 'reader', 'permissions': ['tasks:create'], 'expires_hours': 1})
    with pytest.raises(HTTPException): server_access.by_token(other, grant['token'])
    principal = server_access.by_token(pid, grant['token'])
    token = server_access.PRINCIPAL.set(principal)
    try:
        result = server_access.command(pid, 'tasks:create', 'stable', {}, lambda: {'real': db.uid()})
        assert server_access.command(pid, 'tasks:create', 'stable', {}, lambda: pytest.fail('duplicate')) == result
        with pytest.raises(HTTPException): server_access.command(pid, 'tasks:create', 'stable', {'changed': 1}, lambda: {})
        with pytest.raises(HTTPException): server_access.require(pid, 'exports:read')
        db.execute('UPDATE mcp_server_grants SET revoked=1 WHERE id=?', (grant['id'],))
        with pytest.raises(HTTPException): server_access.command(pid, 'tasks:create', 'new', {}, lambda: {})
    finally: server_access.PRINCIPAL.reset(token)


def test_direct_server_task_and_edit_commands_use_owning_services(client):
    pid = project(client); sid = section(client, pid); revision = save(client, sid, '待修改的合成段落').json()
    grant = server_access.create_grant(pid, {'subject': 'editor', 'permissions': ['tasks:create', 'manuscript:propose', 'tasks:cancel'], 'expires_hours': 1})
    token = server_access.PRINCIPAL.set(server_access.by_token(pid, grant['token']))
    try:
        built = server.build(pid, True)
        commands = {name: built._tool_manager.get_tool(name).fn for name in ['create_backend_task', 'propose_manuscript_edit', 'cancel_backend_task']}
        queued = commands['create_backend_task']('M28', {'expression': '9/3', 'operation': 'evaluate'}, 'queued')
        assert commands['create_backend_task']('M28', {'expression': '9/3', 'operation': 'evaluate'}, 'queued')['id'] == queued['id']
        tasks.run_one(queued['id'])
        result = db.one('SELECT * FROM tasks WHERE id=?', (queued['id'],))
        assert result['status'] == 'succeeded', result.get('error')
        doc = db.loads(revision['document']); node = doc['content'][0]['attrs']['nodeId']
        proposal = commands['propose_manuscript_edit'](sid, revision['id'], [{'node_id': node, 'before': '待修改的合成段落', 'after': '明确建议'}], 'proposal')
        assert not proposal['adopted']
        assert documents.current(__import__('app.security', fromlist=['require_section']).require_section(sid))['text'] == '待修改的合成段落'
    finally: server_access.PRINCIPAL.reset(token)


def test_typed_term_adoption_is_real_and_replay_safe(client):
    pid = project(client); installed = setup_free(client, pid)
    db.execute('INSERT INTO terms VALUES(?,?,?,?)', (db.uid(), pid, 'MCP', 'Model Context Protocol'))
    call = call_business(pid, installed, 'M15', {'term': 'MCP'}, 'term')
    plan = domains.preview(pid, call['id'], 'terminology')
    receipt = domains.import_result(pid, plan)
    assert receipt['objects'][0]['type'] == 'term'
    assert domains.import_result(pid, plan) == receipt
    assert db.one('SELECT COUNT(*) n FROM terms WHERE project_id=?', (pid,))['n'] == 1


def test_statistical_recipe_adopts_a_recomputed_domain_object(client):
    pid = project(client)
    response = client.post(f'/api/v1/projects/{pid}/files', files={'file': ('values.csv', b'x,y\n1,2\n3,4\n5,6\n', 'text/csv')}, data={'role': 'research'})
    assert response.status_code == 200
    fid = response.json()['file']['id']; installed = setup_free(client, pid)
    call = call_business(pid, installed, 'M38', {'data_snapshot_ref': resource_refs.make(pid, 'file', fid), 'method': 'describe', 'columns': ['x'], 'missing_strategy': 'reject'}, 'statistics')
    assert call['state'] == 'completed', call
    plan = domains.preview(pid, call['id'], 'statistics_recipe')
    receipt = domains.import_result(pid, plan)
    row = db.one('SELECT data FROM studio_records WHERE id=?', (receipt['objects'][0]['id'],))
    assert db.loads(row['data'])['recomputed_result']['x']['mean'] == 3


def test_external_export_download_checks_each_chunk_and_revocation(client):
    from app import config
    pid = project(client); eid = db.uid(); raw = b'actual export ' * 50000
    (config.DATA/'exports'/'synthetic.txt').write_bytes(raw)
    db.execute('INSERT INTO exports VALUES(?,?,?,?,?,?)', (eid, pid, '{}', 'synthetic.txt', 'ready', db.now()))
    grant = server_access.create_grant(pid, {'subject': 'downloader', 'permissions': ['exports:read']})
    token = server_access.PRINCIPAL.set(server_access.by_token(pid, grant['token']))
    try:
        tool = server.build(pid, True)._tool_manager.get_tool('read_export_chunk').fn
        sha = hashlib.sha256(raw).hexdigest()
        a = tool(eid, sha, 0, 262144); b = tool(eid, sha, 262144, 262144)
        assert base64.b64decode(a['content_base64']) + base64.b64decode(b['content_base64']) == raw[:524288]
        assert not a['eof']
        with pytest.raises(HTTPException): tool(eid, 'bad-hash')
        db.execute('UPDATE mcp_server_grants SET revoked=1 WHERE id=?', (grant['id'],))
        with pytest.raises(HTTPException): tool(eid, sha, 524288)
    finally: server_access.PRINCIPAL.reset(token)


def test_external_memory_and_skill_have_dedicated_adoption(client):
    from app import project_memory, skill_runtime
    pid = project(client); project_memory.save_memory(pid, {'kind': 'working_hypothesis', 'subject': '条件', 'text': '合成记忆需要复核'})
    installed = setup_free(client, pid)
    call = call_business(pid, installed, 'M26', {'query': '合成', 'conversation_scope': []}, 'memory')
    plan = domains.preview(pid, call['id'], 'external_memory'); receipt = domains.import_result(pid, plan)
    row = db.one('SELECT data FROM studio_records WHERE id=?', (receipt['objects'][0]['id'],))
    assert db.loads(row['data'])['memory_kind'] == 'working_hypothesis'
    assert db.loads(row['data'])['mcp_provenance']['mcp_call_id'] == call['id']
    snap = skill_runtime.snapshot(pid); template = next(row['id'] for row in snap['catalogue'] if row['resources'])
    call = call_business(pid, installed, 'M27', {'template_id': template, 'stage': 'research'}, 'skill')
    plan = domains.preview(pid, call['id'], 'skill'); receipt = domains.import_result(pid, plan)
    adopted = next(row for row in skill_runtime.snapshot(pid)['catalogue'] if row['id'] == receipt['objects'][0]['id'])
    assert adopted['allowed_tools'] == [] and not adopted['automatic']
    assert skill_runtime.load(skill_runtime.snapshot(pid), adopted['id'])['text'].strip()
    assert adopted['resources']
    resource = adopted['resources'][0]
    assert skill_runtime.load(skill_runtime.snapshot(pid), adopted['id'], resource['path'])['content_hash'] == resource['hash']


def test_rule_candidate_adoption_has_source_and_remains_unpublished(client):
    from test_free_sources import peer, configured
    pid = project(client)
    with peer() as origin:
        configured(pid, 'M06', {'allowed_origins': [origin], 'allow_private': True, 'url': origin+'/standard', 'filename': 'standard.txt'})
        installed = setup_free(client, pid)
        call = call_business(pid, installed, 'M06', {'issuer_scope': 'university'}, 'rule-source')
        assert call['outcome'] == 'succeeded', call
        receipt = domains.import_result(pid, domains.preview(pid, call['id'], 'rule_candidates'))
    assert len(receipt['objects']) == 2
    for obj in receipt['objects']:
        row = db.one('SELECT * FROM rules WHERE id=?', (obj['id'],))
        assert row['source_id'] and row['state'] == 'pending'
    assert not db.rows('SELECT * FROM rule_packages WHERE project_id=?', (pid,))
