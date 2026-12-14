"""Omitted units remain unresolved; completion requires a replayable disposition."""
import pytest
from test_workbench import client, project, file
from app import db, tasks, rule_pipeline as pipeline


def rule(sid, text, **extra):
    return {'source_id': sid, 'quote': text, 'statement': text, 'modality': 'mandatory', **extra}


def response(rules, **extra):
    return {'text': db.dumps({'rules': rules, **extra}), 'provider_snapshot': {'model': 'synthetic'}}


def partial(sources, result):
    return pipeline.validated_partial(result, sources, {s['id']: s for s in sources})


def test_omitted_source_is_unresolved_even_without_directive_keywords():
    sources = [{'id': 'a', 'text': '摘要必须说明方法。'}, {'id': 'b', 'text': '综述的组织方式与文献之间的联系。'}]
    good, issues = partial(sources, response([rule('a', sources[0]['text'])]))
    assert len(good) == 1 and set(issues) == {'b'}
    with pytest.raises(pipeline.RuleOutputError, match='尚未完整整理'):
        pipeline.validated(response([rule('a', sources[0]['text'])]), sources, {s['id']: s for s in sources})


def test_broad_evidence_quote_cannot_hide_a_second_omitted_requirement():
    text = '摘要必须说明方法。参考文献至少20篇。'
    sources = [{'id': 's', 'text': text}]
    good, issues = partial(sources, response([rule('s', '摘要必须说明方法。', quote=text)]))
    assert len(good) == 1 and '参考文献至少20篇' in issues['s']


def test_all_literal_requirements_can_jointly_cover_one_source():
    text = '摘要必须说明方法。参考文献至少20篇。'
    sources = [{'id': 's', 'text': text}]
    good, issues = partial(sources, response([rule('s', '摘要必须说明方法'), rule('s', '参考文献至少20篇')]))
    assert len(good) == 2 and not issues


def test_empty_rules_require_classification_instead_of_implying_no_rule():
    sources = [{'id': 's', 'text': '研究方法与技术路线。'}]
    assert 's' in partial(sources, response([]))[1]
    result = response([], dispositions=[{'source_id': 's', 'unit_id': 'U1', 'kind': 'heading', 'reason': '仅为章节标题'}])
    assert partial(sources, result) == ([], {})


@pytest.mark.parametrize('entry', [
    {'source_id': 'foreign', 'unit_id': 'U1', 'kind': 'heading', 'reason': '标题'},
    {'source_id': 's', 'unit_id': 'U999', 'kind': 'heading', 'reason': '标题'},
    {'source_id': 's', 'unit_id': 'U1', 'kind': 'heading', 'reason': ''},
    {'source_id': 's', 'unit_id': 'U1', 'kind': 'uncertain', 'reason': '需要核对适用范围'},
])
def test_unusable_or_uncertain_classification_cannot_complete_source(entry):
    sources = [{'id': 's', 'text': '研究方法与技术路线。'}]
    assert 's' in partial(sources, response([], dispositions=[entry]))[1]


def test_uncertain_disposition_does_not_become_complete_even_with_a_rule():
    sources = [{'id': 's', 'text': '摘要必须说明方法。'}]
    result = response([rule('s', sources[0]['text'])], dispositions=[
        {'source_id': 's', 'unit_id': 'U1', 'kind': 'uncertain', 'reason': '适用论文类型未确定'}])
    assert 's' in partial(sources, result)[1]


def start(c, pid, fid, **extra):
    result = c.post(f'/api/v1/projects/{pid}/rules/ai-extract', json={
        'file_ids': [fid], 'automatic': True, 'budget_limit': 5, 'semantic_review': False, **extra})
    assert result.status_code == 200, result.text
    return result.json()


def test_partial_batch_stays_incomplete_and_resume_only_requests_missing_source(client, monkeypatch):
    pid = project(client)
    f = file(client, pid, '摘要必须说明方法。', role='rules')
    first = db.one('SELECT * FROM sources WHERE file_id=?', (f['id'],))
    other = db.uid()
    db.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?)', (other, f['id'], first['page_id'], '{}',
               '参考文献至少20篇。', '参考文献至少20篇。', 'rule_candidate', 'native', 0))
    seen = []
    def fake(task, system, user, manifest, **kwargs):
        sources = db.loads(user)['sources']
        seen.append([s['source_id'] for s in sources])
        chosen = sources[:1] if len(seen) == 1 else sources
        return response([rule(s['source_id'], s['text']) for s in chosen])
    monkeypatch.setattr(tasks, 'model_call', fake)
    t = start(client, pid, f['id'], auto_publish=True)
    assert tasks.run_one()
    saved = client.get('/api/v1/tasks/' + t['id']).json()
    assert saved['result']['publication_blockers'][0]['code'] == 'RULE_EXTRACTION_INCOMPLETE'
    assert not db.rows('SELECT * FROM rule_packages')
    assert saved['status'] in ('queued', 'incomplete') and not saved['result']['complete'], saved
    assert saved['result']['processed_source_units'] == 1
    missing = saved['result']['unresolved_items'][0]['source_id']
    work = db.one('SELECT * FROM rule_work_items WHERE source_id=?', (missing,))
    assert work['state'] == 'needs_resolution'
    assert db.loads(work['result'])['coverage']['missing_units']
    # The existing scheduler allows one bounded retry of unresolved content.
    assert tasks.run_one(t['id'])
    saved2 = client.get('/api/v1/tasks/' + t['id']).json()
    assert saved2['status'] == 'succeeded' and saved2['result']['complete'], saved2
    assert len(seen) == 2 and seen[1] == [missing]


def test_non_rule_content_and_reason_are_saved_and_reused(client, monkeypatch):
    pid = project(client)
    f = file(client, pid, '研究方法与技术路线。', role='rules')
    calls = []
    def fake(task, system, user, manifest, **kwargs):
        calls.append(1)
        sources = db.loads(user)['sources']
        return response([], dispositions=[{'source_id': s['source_id'], 'unit_id': u['unit_id'],
            'kind': 'heading', 'reason': '章节导航标题，无独立写作要求'} for s in sources for u in s['units']])
    monkeypatch.setattr(tasks, 'model_call', fake)
    t = start(client, pid, f['id'])
    assert tasks.run_one()
    saved = client.get('/api/v1/tasks/' + t['id']).json()
    assert saved['status'] == 'succeeded', saved
    work = db.one('SELECT * FROM rule_work_items')
    proof = db.loads(work['result'])['coverage']
    assert work['state'] == 'completed_empty' and proof['complete']
    assert proof['dispositions'][0]['text'] == '研究方法与技术路线。'
    assert proof['dispositions'][0]['reason'] == '章节导航标题，无独立写作要求'
    assert not db.rows('SELECT * FROM rules')
    start(client, pid, f['id'])
    assert tasks.run_one()
    assert len(calls) == 1


def test_document_rebuild_cannot_hide_implicit_guidance_behind_one_rule():
    from app import rule_rebuild
    text = '摘要必须说明方法。综述围绕主题比较研究之间的联系。'
    batch = {'target_unit_ids': ['original'], 'units': [{'id': 'original', 'text': text}]}
    result = {'covered_unit_ids': ['original'], 'items': [{'unit_id': 'original',
        'quote': '摘要必须说明方法。', 'purpose': 'requirement', 'reason': '原文明确写作要求',
        'conditions': [], 'confidence': .9}]}
    with pytest.raises(ValueError, match='原文覆盖不完整'):
        rule_rebuild.validate(result, batch)
    result['items'].append({'unit_id': 'original', 'quote': '综述围绕主题比较研究之间的联系。',
        'purpose': 'knowledge', 'reason': '保留综述组织方法指导', 'conditions': [], 'confidence': .9})
    assert len(rule_rebuild.validate(result, batch)[0]) == 2


def test_unit_id_protocol_accounts_for_every_remaining_unit():
    sources = [{'id': 's', 'text': '摘要必须说明方法。综述围绕主题比较研究之间的联系。'}]
    result = response([{'source_id': 's', 'unit_id': 'U1', 'modality': 'mandatory'}])
    good, issues = partial(sources, result)
    assert len(good) == 1 and '综述围绕主题' in issues['s']
    result = response([{'source_id': 's', 'unit_id': 'U1', 'modality': 'mandatory'}], dispositions=[
        {'source_id': 's', 'unit_id': 'U2', 'kind': 'knowledge', 'reason': '保留综述组织方法指导'}])
    assert not partial(sources, result)[1]


@pytest.mark.parametrize('previous_state', ['completed_empty', 'unresolved_remote'])
def test_old_work_records_are_reaudited_without_losing_unknown_request_protection(client, monkeypatch, previous_state):
    pid = project(client)
    f = file(client, pid, '摘要必须说明方法。', role='rules')
    source = pipeline.source_scope(pid, [f['id']])[0]
    chunk = pipeline.batches([source])[0]
    item = chunk[0]
    prior = tasks.enqueue(pid, 'rules_ai', {})
    db.execute("UPDATE tasks SET status='incomplete' WHERE id=?", (prior['id'],))
    db.execute('INSERT INTO rule_work_items(project_id,item_key,source_id,source_hash,part_start,part_end,version,state,result,error,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
        (pid, item['item_key'], item['id'], item['source_hash'], 0, len(item['text']), pipeline.VERSION,
         previous_state, '{}', 'historical request', db.now()))
    # Old batch events used to overwrite unresolved sources as completed.
    db.execute('INSERT INTO task_events(task_id,event_type,payload,created_at) VALUES(?,?,?,?)',
        (prior['id'], 'rules_batch_completed', db.dumps({'version': pipeline.VERSION, 'batch_key': pipeline.batch_key(chunk), 'added': 1}), db.now()))
    calls = []
    def fake(task, system, user, manifest, **kwargs):
        calls.append(1)
        return response([rule(source['id'], source['text'])])
    monkeypatch.setattr(tasks, 'model_call', fake)
    current = start(client, pid, f['id'])
    assert tasks.run_one(current['id'])
    saved = client.get('/api/v1/tasks/' + current['id']).json()
    if previous_state == 'completed_empty':
        assert calls == [1] and saved['result']['complete'], saved
        proof = db.loads(db.one('SELECT result FROM rule_work_items')['result'])['coverage']
        assert proof['complete'] and proof['schema'] == pipeline.COVERAGE_VERSION
    else:
        assert not calls and not saved['result']['complete'], saved
        assert db.one('SELECT state FROM rule_work_items')['state'] == 'unresolved_remote'
