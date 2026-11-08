"""Shared investigations preserve original sources and isolate project histories."""
import pytest
from fastapi import HTTPException
from test_workbench import client, project, section, file, manual_package
from app import db, investigations, tasks, research_records, security
from test_paper_writing import manuscript, launch


def investigation(c, pid, sid=None, files=None):
    response = c.post(f'/api/v1/projects/{pid}/investigations', json={
        'topic': '权限管理如何限制操作范围？', 'section_id': sid, 'file_ids': files or [],
    })
    assert response.status_code == 200, response.text
    return response.json()


def test_same_investigation_across_three_modes_keeps_frozen_inputs(client):
    pid = project(client); sid = section(client, pid)
    original = file(client, pid, '权限管理采用角色检查，适用范围仅为项目成员。')
    record = investigation(client, pid, sid, [original['id']])
    queued = []
    for kind, extra in [('write', {'section_id': sid}), ('write_paper', {}), ('studio', {'action': 'chat'})]:
        queued.append(tasks.enqueue(pid, kind, {**extra, 'investigation_id': record['id'], 'investigation_revision': record['revision']}))
    snapshots = [investigations.frozen(task) for task in queued]
    assert all(value['source_refs'] == snapshots[0]['source_refs'] for value in snapshots)
    assert snapshots[0]['file_ids'] == [original['id']]
    updated = client.patch(f'/api/v1/projects/{pid}/investigations/{record["id"]}', json={
        'revision': record['revision'], 'goal': 'research', 'topic': '新的调查目标',
    })
    assert updated.status_code == 200, updated.text
    assert all(investigations.frozen(task)['topic'] == record['data']['topic'] for task in queued)
    history = client.get(f'/api/v1/projects/{pid}/investigations/{record["id"]}').json()
    assert {row['kind'] for row in history['tasks']} == {'write', 'write_paper', 'studio'}
    assert history['status'] == 'running'
    assert not db.rows('SELECT * FROM generation_runs')


def test_cross_project_resources_and_stale_updates_are_rejected(client):
    pid = project(client); other = project(client); sid = section(client, other)
    original = file(client, other)
    for body in [{'topic': '范围', 'section_id': sid}, {'topic': '范围', 'file_ids': [original['id']]}]:
        assert client.post(f'/api/v1/projects/{pid}/investigations', json=body).status_code == 404
    record = investigation(client, pid)
    assert client.get(f'/api/v1/projects/{other}/investigations/{record["id"]}').status_code == 404
    with pytest.raises(HTTPException) as failure:
        tasks.enqueue(other, 'write', {'investigation_id': record['id']})
    assert failure.value.status_code == 404
    path = f'/api/v1/projects/{pid}/investigations/{record["id"]}'
    assert client.patch(path, json={'revision': record['revision'], 'goal': 'full_article'}).status_code == 200
    assert client.patch(path, json={'revision': record['revision'], 'topic': '过期覆盖'}).status_code == 409
    with pytest.raises(HTTPException) as failure:
        tasks.enqueue(pid, 'write', {'investigation_id': record['id'], 'investigation_revision': record['revision']})
    assert failure.value.status_code == 409


def test_shared_originals_are_actually_read_and_permissions_rechecked(client):
    pid = project(client); sid = section(client, pid)
    original = file(client, pid, '权限管理适用于项目成员，不代表已经完成线上测试。')
    record = investigation(client, pid, sid, [original['id']])
    task = tasks.enqueue(pid, 'write', {'investigation_id': record['id']})
    context = investigations.frozen(task)
    bundle = investigations.writing_context(pid, sid, context)
    assert any('不代表已经完成线上测试' in item['text'] for item in bundle['primary_evidence'])
    originals, gaps = investigations.chat_context(pid, context)
    assert any('不代表已经完成线上测试' in item['text'] for item in originals)
    assert not gaps
    client.patch('/api/v1/files/' + original['id'], json={'egress': 'local_only'})
    for read in [lambda: investigations.writing_context(pid, sid, context), lambda: investigations.chat_context(pid, context)]:
        with pytest.raises(HTTPException):
            read()
    with pytest.raises(HTTPException):
        tasks.enqueue(pid, 'write', {'investigation_id': record['id']})


def test_normal_writing_endpoint_binds_session_and_v2_list(client):
    pid = project(client); sid = section(client, pid); manual_package(client, pid)
    record = investigation(client, pid, sid)
    response = client.post(f'/api/v1/sections/{sid}/writing-tasks', json={
        'operation': 'generate', 'base_revision_id': None,
        'investigation_id': record['id'], 'investigation_revision': record['revision'],
    })
    assert response.status_code == 200, response.text
    task = db.one('SELECT * FROM tasks WHERE id=?', (response.json()['id'],))
    assert investigations.frozen(task)['topic'] == record['data']['topic']
    response = client.get(f'/api/v2/projects/{pid}/investigations/{record["id"]}')
    assert response.status_code == 200, response.text
    assert response.json()['data']['tasks'][0]['id'] == task['id']


def test_invalid_inputs_and_forged_snapshot_do_not_reach_a_model(client):
    pid = project(client)
    for body in [{'topic': ' '}, {'topic': '范围', 'goal': []}, {'topic': '范围', 'section_id': []}, {'topic': '范围', 'file_ids': 'x'}]:
        assert client.post(f'/api/v1/projects/{pid}/investigations', json=body).status_code == 422
    task = tasks.enqueue(pid, 'write', {'investigation_context': {'topic': '客户端伪造的冻结输入'}})
    context = investigations.frozen(task)
    assert context['origin'] == 'task_inputs'
    assert '客户端伪造' not in context['topic']
    assert not db.rows('SELECT * FROM generation_runs')


def test_full_paper_pipeline_supplies_shared_topic_and_originals(manuscript):
    env = manuscript; pid = env['pid']; c = env['client']
    original = file(c, pid, '调查优先资料：角色检查适用于项目成员，结果尚待实际验证。')
    record = investigation(c, pid, env['sections'][2]['id'], [original['id']])
    response = launch(env, investigation_id=record['id'], investigation_revision=record['revision'])
    assert response.status_code == 200, response.text
    tid = response.json()['id']
    assert tasks.run_one()
    task = db.one('SELECT * FROM tasks WHERE id=?', (tid,))
    assert task['status'] == 'succeeded', task['error']
    drafts = [call for call in env['calls'] if call.get('section') and call.get('operation') in ('generate', 'revise')]
    assert drafts
    for call in drafts:
        assert call.get('investigation', {}).get('topic') == record['data']['topic'], list(call)
        assert call['investigation']['goal'] == 'full_article'
        assert '结果尚待实际验证' in db.dumps({'sources': call['sources'], 'knowledge_units': call.get('knowledge_units')})


def test_original_endpoints_prepare_research_without_a_user_session(manuscript):
    from app import assistant_service
    env = manuscript; c = env['client']; pid = env['pid']; sid = env['sections'][2]['id']
    original = file(c, pid, '权限管理适用于项目成员，尚未验证线上效果。')
    topic = '权限管理适用什么条件？'
    write = c.post(f'/api/v1/sections/{sid}/writing-tasks', json={
        'operation': 'generate', 'base_revision_id': None, 'instruction': topic,
    })
    assert write.status_code == 200, write.text
    paper = launch(env, instruction=topic)
    assert paper.status_code == 200, paper.text
    conversation = research_records.save(pid, 'conversation', {'title': '原有对话', 'agent_id': 'academic'})
    chat = assistant_service.send_message(pid, conversation['id'], {'text': topic, 'file_ids': [original['id']], 'use_knowledge': False})
    queued = [db.one('SELECT * FROM tasks WHERE id=?', (response.json()['id'],)) for response in (write, paper)] + [chat]
    contexts = [investigations.frozen(task) for task in queued]
    assert [ctx['goal'] for ctx in contexts] == ['quick_write', 'full_article', 'research']
    assert all(ctx['topic'] == topic and ctx['origin'] == 'task_inputs' and ctx['id'] is None for ctx in contexts)
    source_ids = {row['id'] for row in db.rows('SELECT id FROM sources WHERE file_id=?', (original['id'],))}
    assert all(any(ref['id'] in source_ids for ref in ctx['source_refs']) for ctx in contexts)
    assert not research_records.list_records(pid, 'investigation')
    assert not db.rows('SELECT * FROM generation_runs')


def test_automatic_scope_obeys_agent_permissions_and_current_question(client):
    from app import assistant_service
    pid = project(client); original = file(client, pid, '权限管理原文，不应在关闭知识库后自动发给助手。')
    conversation = research_records.save(pid, 'conversation', {'title': '聊天', 'agent_id': 'academic'})
    task = assistant_service.send_message(pid, conversation['id'], {'text': '你好', 'use_knowledge': False})
    context = investigations.frozen(task)
    assert context['topic'] == '你好' and context['source_refs'] == []
    # A later chapter request derives its own goal instead of inheriting the chat.
    sid = section(client, pid)
    next_task = tasks.enqueue(pid, 'write', {'section_id': sid, 'instruction': '新的章节要求'})
    assert investigations.frozen(next_task)['topic'] == '新的章节要求'
    assert not research_records.list_records(pid, 'investigation')
    with pytest.raises(HTTPException):
        tasks.enqueue(project(client), 'write', {'section_id': sid, 'instruction': '跨项目'})


def test_automatic_scope_revalidates_sources_and_preserves_editing_operations(client):
    pid = project(client); sid = section(client, pid)
    original = file(client, pid, '权限管理仅用于项目成员。')
    task = tasks.enqueue(pid, 'write', {'section_id': sid, 'instruction': '权限管理'})
    context = investigations.frozen(task)
    assert investigations.writing_context(pid, sid, context)['primary_evidence']
    client.patch('/api/v1/files/' + original['id'], json={'egress': 'local_only'})
    with pytest.raises(HTTPException):
        investigations.validate(pid, context)
    for operation in ('polish', 'translate'):
        assert investigations.frozen(tasks.enqueue(pid, 'write', {'section_id': sid, 'operation': operation})) is None


def test_automatic_selected_sources_skip_superseded_and_excluded_pages(client):
    pid = project(client); sid = section(client, pid)
    original = file(client, pid, '被替换的权限管理原文。')
    source = db.one('SELECT id FROM sources WHERE file_id=?', (original['id'],))
    payload = {'section_id': sid, 'instruction': '权限管理', 'file_ids': [original['id']]}
    db.set_setting('document_observation_supersessions', {source['id']: {'replacement_source_id': None}})
    assert investigations.freeze_payload(pid, 'write', payload)['investigation_context']['source_refs'] == []
    db.set_setting('document_observation_supersessions', {})
    db.execute("UPDATE pages SET review_state='not_applicable' WHERE file_id=?", (original['id'],))
    assert investigations.freeze_payload(pid, 'write', payload)['investigation_context']['source_refs'] == []


def test_first_assistant_read_does_not_invalidate_its_own_file_snapshot(client, monkeypatch):
    from app import assistant_service
    from test_studio import mock_model
    pid = project(client); original = file(client, pid, '权限管理仅适用于项目成员。')
    conversation = research_records.save(pid, 'conversation', {'title': '首次阅读', 'agent_id': 'academic'})
    mock_model(monkeypatch, {'text': '只描述资料中的适用条件。', 'citations': []})
    task = assistant_service.send_message(pid, conversation['id'], {
        'text': '权限管理适用条件', 'file_ids': [original['id']], 'use_knowledge': False,
    })
    from task_test_helpers import dispatch_claimed
    result = dispatch_claimed(task)
    assert result['message']['data']['text'] == '只描述资料中的适用条件。'
    investigations.validate(pid, investigations.frozen(task))
