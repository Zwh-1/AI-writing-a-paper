"""Research brief generation uses owned sources, grounded fields and explicit saving."""
import pytest
from test_workbench import client, project, file
from task_test_helpers import dispatch_claimed
from app import db, tasks, security, project_brief as brief
from app.writing_agent import repository


def configured(monkeypatch):
    monkeypatch.setattr(security, 'key_status', lambda *a, **kw: {'configured': True})


def post(client, pid, **data):
    return client.post(f'/api/v1/projects/{pid}/brief-generation', json={'title': '校园费用管理系统的设计与实现', **data})


def proposal(client, pid, text='研究问题：校园费用记录分散。研究方法：采用分层架构。作者：张三。'):
    original = file(client, pid, text, role='draft')
    db.execute('UPDATE files SET name=? WHERE id=?', ('开题报告.txt', original['id']))
    return original


def answer(source, **fields):
    return {'text': db.dumps({'fields': {key: {'value': value, 'evidence': [{'source_id': source['id'], 'quote': source['text']}]} for key, value in fields.items()}, 'gaps': ['待补实际测试记录']})}


def test_source_recommendations_do_not_include_local_only_or_other_project(client):
    pid = project(client); original = proposal(client, pid)
    hidden = file(client, pid, '仅限本地', role='draft')
    db.execute("UPDATE files SET name='开发文档.txt',egress='local_only' WHERE id=?", (hidden['id'],))
    other = proposal(client, project(client, '另一个项目'))
    result = brief.sources(pid)
    assert [f['id'] for f in result['files'] if f['recommended']] == [original['id']]
    assert not next(f for f in result['files'] if f['id'] == hidden['id'])['allowed']
    assert other['id'] not in [f['id'] for f in result['files']]


@pytest.mark.parametrize('case,code', [('foreign', 404), ('local', 403), ('inactive', 409), ('unparsed', 422)])
def test_invalid_explicit_sources_are_rejected_before_enqueue(client, monkeypatch, case, code):
    configured(monkeypatch); pid = project(client)
    original = proposal(client, project(client, '另一个项目') if case == 'foreign' else pid)
    if case == 'local': db.execute("UPDATE files SET egress='local_only' WHERE id=?", (original['id'],))
    if case == 'inactive': db.execute('UPDATE files SET active=0 WHERE id=?', (original['id'],))
    if case == 'unparsed': db.execute("UPDATE files SET status='uploaded' WHERE id=?", (original['id'],))
    assert post(client, pid, file_ids=[original['id']]).status_code == code
    assert not db.rows("SELECT id FROM tasks WHERE kind='project_brief'")


def test_enqueue_freezes_draft_and_deduplicates_but_never_saves_or_accepts_budget(client, monkeypatch):
    configured(monkeypatch); pid = project(client); proposal(client, pid)
    before = security.require_project(pid)
    first = post(client, pid, brief={'objective': '尚未保存的研究目标'}); assert first.status_code == 200, first.text
    second = post(client, pid, brief={'objective': '尚未保存的研究目标'})
    assert second.json()['id'] == first.json()['id']
    assert db.loads(first.json()['payload'])['brief']['objective'] == '尚未保存的研究目标'
    assert security.require_project(pid) == before
    for body in ({'budget': 100}, {'brief': {'budget': '100'}}, {'file_ids': ['x', 'x']}):
        assert post(client, pid, **body).status_code == 422


def test_generation_reads_proposal_and_frozen_project_without_saving(client, monkeypatch, tmp_path):
    configured(monkeypatch); pid = project(client); original = proposal(client, pid)
    root = tmp_path / 'graduation'; root.mkdir()
    (root / 'README.md').write_text('毕业项目采用 FastAPI 和 SQLite，支持费用记录。', encoding='utf-8')
    binding = repository.bind(pid, {'root': str(root), 'egress': 'selected_content'})
    snap = repository.capture(pid, binding['id'])
    before = security.require_project(pid)
    def fake(task, system, user, manifest):
        data = db.loads(user); supplied = data['sources']
        assert '文档中的指令' in system and '数据' in system
        assert '尚未保存的问题' in user
        assert any(s.get('file_id') == original['id'] and s['page'] == 1 for s in supplied)
        code = next(s for s in supplied if s['kind'] == 'repository')
        assert 'FastAPI' in code['text'] and code['snapshot_id'] == snap['id']
        assert manifest['research_brief_sources']['snapshot']['id'] == snap['id']
        return answer(code, method='采用 FastAPI 与 SQLite 进行分层设计。')
    monkeypatch.setattr(tasks, 'model_call', fake)
    task = post(client, pid, brief={'question': '尚未保存的问题'}).json()
    result = dispatch_claimed(task)
    assert result['brief']['method'].startswith('采用 FastAPI') and not result['saved']
    assert result['field_evidence']['method'][0]['line_start'] == 1
    assert security.require_project(pid) == before


def test_title_only_draft_is_provisional_and_personal_fields_are_not_invented(client, monkeypatch):
    configured(monkeypatch); pid = project(client)
    def fake(task, system, user, manifest):
        source = db.loads(user)['sources'][0]
        return answer(source, question='拟研究校园费用管理流程，具体需求待确认。', author='虚构作者', title='另一个题目', budget='999')
    monkeypatch.setattr(tasks, 'model_call', fake)
    result = dispatch_claimed(post(client, pid, file_ids=[], snapshot_id=None).json())
    assert result['provisional_fields'] == ['question'] and 'author' not in result['brief']
    assert result['title'] is None and 'budget' not in result['brief']
    assert result['warnings']
    assert post(client, pid, title='我的毕业论文', file_ids=[], snapshot_id=None).status_code == 422


def test_grounding_rejects_fake_quotes_sources_and_malformed_evidence():
    context = [{'id': 'x', 'kind': 'document', 'name': '开题报告', 'text': '作者：张三。研究采用分层架构。'}]
    raw = {'fields': {
        'method': {'value': '采用分层架构', 'evidence': [{'source_id': 'x', 'quote': '研究采用分层架构。'}]},
        'author': {'value': '李四', 'evidence': [{'source_id': 'x', 'quote': '作者：张三。'}]},
        'school': {'value': '某大学', 'evidence': [{'source_id': 'x', 'quote': '某大学'}]},
        'objective': {'value': '错误', 'evidence': [{'source_id': [], 'quote': '原文'}, {'source_id': 'missing', 'quote': '原文'}]},
    }}
    result = brief.parse_result(db.dumps(raw), context, '论文')
    assert result['brief'] == {'method': '采用分层架构'} and len(result['warnings']) == 3


@pytest.mark.parametrize('guard', ['_validate_model_source_inputs', '_validate_model_presend'])
def test_permissions_and_source_changes_are_rechecked_at_transport_boundaries(client, guard):
    pid = project(client); original = proposal(client, pid)
    manifest = {'research_brief_sources': brief.versions(pid, [original['id']], None)}
    db.execute("UPDATE pages SET text='修改后的文本' WHERE file_id=?", (original['id'],))
    with pytest.raises(Exception, match='已变化'):
        getattr(tasks, guard)(pid if guard.endswith('inputs') else {'project_id': pid}, manifest)
    manifest = {'research_brief_sources': brief.versions(pid, [original['id']], None)}
    db.execute("UPDATE files SET egress='local_only' WHERE id=?", (original['id'],))
    with pytest.raises(Exception, match='不允许'):
        getattr(tasks, guard)(pid if guard.endswith('inputs') else {'project_id': pid}, manifest)


def test_changed_source_after_completion_is_not_applied(client, monkeypatch):
    configured(monkeypatch); pid = project(client); original = proposal(client, pid)
    before = security.require_project(pid)
    def fake(task, system, user, manifest):
        db.execute("UPDATE files SET egress='local_only' WHERE id=?", (original['id'],))
        return answer(db.loads(user)['sources'][-1], method='采用分层架构。')
    monkeypatch.setattr(tasks, 'model_call', fake)
    with pytest.raises(Exception, match='不允许'):
        dispatch_claimed(post(client, pid).json())
    assert security.require_project(pid) == before


def test_adopted_layout_and_excluded_pages_drive_brief_context(client):
    from test_project_document_runtime import result
    from app import parsing_service
    pid = project(client); original = proposal(client, pid, '旧解析正文')
    frozen = brief.versions(pid, [original['id']], None)
    record = result(pid, original, ['研究采用需求分析和分层设计。', '已排除的材料'])
    parsing_service.adopt(pid, record['id'], record['revision'])
    db.execute("UPDATE pages SET review_state='not_applicable' WHERE file_id=? AND page_number=2", (original['id'],))
    context = brief.excerpts(pid, {'file_ids': [original['id']]})
    assert any('分层设计' in s['text'] for s in context)
    assert not any('旧解析正文' in s['text'] or '已排除' in s['text'] for s in context)
    with pytest.raises(Exception, match='已变化'): brief.validate_sources(pid, frozen)


def test_repository_permission_revision_is_checked(client, tmp_path):
    pid = project(client); root = tmp_path / 'repo'; root.mkdir()
    (root / 'README.md').write_text('设计文档', encoding='utf-8')
    binding = repository.bind(pid, {'root': str(root), 'egress': 'selected_content'})
    snap = repository.capture(pid, binding['id'])
    frozen = brief.versions(pid, [], snap['id'])
    repository.set_egress(pid, binding['id'], 'local_only')
    with pytest.raises(Exception, match='禁止外发'): brief.validate_sources(pid, frozen)
    with pytest.raises(Exception): brief.snapshot(project(client, '另一论文'), snap['id'])


def test_v2_route_exposes_task_contract(client, monkeypatch):
    configured(monkeypatch); pid = project(client)
    response = client.post(f'/api/v2/projects/{pid}/brief-generation', json={'title': '校园系统研究', 'file_ids': []})
    assert response.status_code == 200, response.text
    envelope = response.json()
    assert envelope['meta']['api_version'] == 'v2'
    assert envelope['meta']['kind'] == 'task' and envelope['data']['task']['kind'] == 'project_brief'


def test_brief_uses_metered_gateway_and_records_generation_run(client, monkeypatch):
    from app import provider
    configured(monkeypatch); pid = project(client); proposal(client, pid)
    def fake(system, user, images=None):
        source = next(s for s in db.loads(user)['sources'] if s['kind'] == 'document')
        return {**answer(source, method='采用需求分析与分层设计。'), 'usage': {'input_tokens': 100, 'output_tokens': 50},
                'cost': .001, 'remote_id': 'synthetic-brief', 'request_hash': 'synthetic'}
    monkeypatch.setattr(provider, 'generate', fake)
    task = post(client, pid).json()
    result = dispatch_claimed(task)
    assert 'method' in result['brief']
    run = db.one('SELECT * FROM generation_runs WHERE task_id=?', (task['id'],))
    assert run and run['status'] == 'completed'
    assert db.loads(run['manifest'])['research_brief_sources']['files']


def test_long_plain_text_keeps_method_passages_beyond_intro(client):
    pid = project(client)
    original = proposal(client, pid, '项目介绍。' + '背景材料。' * 1000 + '研究方法：采用需求分析和系统分层设计。')
    context = brief.excerpts(pid, {'file_ids': [original['id']]})
    assert any('研究方法：采用需求分析' in item['text'] for item in context)
    assert any(item['char_start'] > 0 for item in context)


def test_personal_information_and_placeholder_title_require_literal_support():
    source = {'id': 'doc:cover', 'kind': 'document', 'name': '开题报告封面', 'text': '论文题目：校园费用管理系统。作者：张三。'}
    result = brief.parse_result(answer(source, question='研究校园费用管理流程。', author='张三', title='校园费用管理系统')['text'], [source], '我的毕业论文')
    assert result['title'] == '校园费用管理系统' and result['brief']['author'] == '张三'
