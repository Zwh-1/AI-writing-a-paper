"""Recovery and repeated review preserve a completed report without new HTTPs."""
from copy import deepcopy

import pytest
from fastapi import HTTPException
from test_workbench import client  # noqa: F401
from test_paper_writing import finish  # noqa: F401
from test_paper_review_coverage import manuscript, base_manuscript  # noqa: F401
from app import db, documents, paper_review_identity, paper_writing as paper, provider, tasks
from app.ai_runtime import policy
from app.writing_agent import paper_pipeline


def test_complete_checkpoint_resume_makes_no_generation_or_review_request(manuscript, monkeypatch):
    tid, output = finish(manuscript)
    assert output['whole_paper_review']['review_manifest']
    db.execute("UPDATE tasks SET status='running',attempt=attempt+1 WHERE id=?", (tid,))
    task = db.one('SELECT * FROM tasks WHERE id=?', (tid,))
    monkeypatch.setattr(provider, 'generate', lambda *a, **k: pytest.fail('completed checkpoint sent another paid request'))
    monkeypatch.setattr(paper_pipeline, 'review', lambda *a, **k: pytest.fail('completed report was reviewed from the beginning'))
    result = paper.run(task)
    assert result['paper_hash'] == output['paper_hash']
    assert result['whole_paper_review']['coverage_complete'] is True
    assert result['whole_paper_review']['reuse']['http_requests'] == 0


def test_new_recheck_task_can_reuse_the_complete_original_report(manuscript, monkeypatch):
    tid, output = finish(manuscript)
    source = db.one('SELECT * FROM tasks WHERE id=?', (tid,))
    payload = db.loads(source['payload'])
    with policy.inherit_protocol(source):
        task = tasks.enqueue(manuscript['pid'], 'write_paper_review', {
            'source_task_id': tid, 'paper_hash': output['paper_hash'],
            'whole_paper_review_profile_id': payload['whole_paper_review_profile_id'],
            'budget_limit': payload['budget_limit'],
            **{key: payload[key] for key in ('prompt_layout_version', 'model_view_version',
                'verification_scope_version', 'revision_protocol_version', 'skill_ids') if key in payload}})
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?", (task['id'],))
    task = db.one('SELECT * FROM tasks WHERE id=?', (task['id'],))
    monkeypatch.setattr(provider, 'generate', lambda *a, **k: pytest.fail('new task id repeated the same complete review'))
    result = paper.process_recheck(task, db.loads(task['payload']))
    assert result['whole_paper_review']['reuse']['http_requests'] == 0
    assert result['whole_paper_review']['run_ids'] == output['whole_paper_review']['run_ids']
    assert not db.rows('SELECT id FROM generation_runs WHERE task_id=?', (task['id'],))


def test_force_review_requires_new_review_instead_of_reusing_completed_report(manuscript, monkeypatch):
    tid, output = finish(manuscript)
    task = db.one('SELECT * FROM tasks WHERE id=?', (tid,))
    payload = db.loads(task['payload']);payload['force_review'] = True
    task['payload'] = db.dumps(payload)
    assert paper_review_identity.completed(task, output, output['whole_paper_review']['review_input_hash']) is None


@pytest.mark.parametrize('change', ['paragraph', 'outline', 'skill'])
def test_review_identity_tracks_actual_content_and_guidance(manuscript, change):
    tid, output = finish(manuscript)
    task = db.one('SELECT * FROM tasks WHERE id=?', (tid,))
    profile = db.loads(task['payload'])['whole_paper_review_profile_id']
    candidates = [{k: item.get(k) for k in
        ('section_id', 'title', 'document', 'text', 'manifest', 'revision_id', 'writing_quality')}
        for item in output['paper_sections']]
    original = paper_review_identity.identity(task, candidates, profile)
    if change == 'paragraph':
        candidates[0]['document'] = documents.text_document('已修改的摘要。')
        candidates[0]['text'] = '已修改的摘要。'
    elif change == 'outline':
        db.execute('UPDATE sections SET title=? WHERE id=?', ('目录标题已改', candidates[0]['section_id']))
    else:
        payload = db.loads(task['payload']);payload['skill_ids'] = ['different-guidance']
        task['payload'] = db.dumps(payload)
    assert paper_review_identity.identity(task, candidates, profile) != original


def test_review_identity_tracks_original_source_content_even_without_version_metadata(manuscript, monkeypatch):
    tid, output = finish(manuscript)
    task = db.one('SELECT * FROM tasks WHERE id=?', (tid,))
    profile = db.loads(task['payload'])['whole_paper_review_profile_id']
    from app import writing_review_context
    monkeypatch.setattr(writing_review_context, 'restore', lambda *a, **k: ([{'id': 'same-source', 'text': 'original text'}], {}))
    original = paper_review_identity.identity(task, output['paper_sections'], profile)
    monkeypatch.setattr(writing_review_context, 'restore', lambda *a, **k: ([{'id': 'same-source', 'text': 'updated text'}], {}))
    assert paper_review_identity.identity(task, output['paper_sections'], profile) != original


def test_full_report_reuse_still_checks_current_provenance(manuscript, monkeypatch):
    tid, output = finish(manuscript)
    task = db.one('SELECT * FROM tasks WHERE id=?', (tid,))
    db.execute("UPDATE tasks SET status='running' WHERE id=?", (tid,))
    from app.writing_agent import impact
    monkeypatch.setattr(impact, 'check_manifest', lambda *a, **k: ['permission revoked'])
    with pytest.raises(HTTPException, match='权限已变化'):
        paper_review_identity.completed(task, output, output['whole_paper_review']['review_input_hash'])


def test_completed_report_does_not_bypass_cancellation(manuscript):
    tid, output = finish(manuscript)
    task = db.one('SELECT * FROM tasks WHERE id=?', (tid,))
    db.execute("UPDATE tasks SET status='running',cancel_requested=1 WHERE id=?", (tid,))
    with pytest.raises(InterruptedError):
        paper_review_identity.completed(task, output, output['whole_paper_review']['review_input_hash'])


def test_incomplete_or_changed_report_never_becomes_reusable(manuscript):
    tid, output = finish(manuscript)
    task = db.one('SELECT * FROM tasks WHERE id=?', (tid,))
    input_hash = output['whole_paper_review']['review_input_hash']
    for field, value in [('coverage_complete', False), ('status', 'failed'),
                         ('review_manifest', {}), ('paper_hash', 'different'),
                         ('run_ids', []), ('verification_run_id', 'missing'),
                         ('findings', [{'message': 'locally changed report'}])]:
        broken = deepcopy(output)
        broken['whole_paper_review'][field] = value
        assert paper_review_identity.completed(task, broken, input_hash) is None


def test_review_identity_checks_rule_source_permissions(manuscript, monkeypatch):
    from app import security
    pid = manuscript['pid']
    profile = paper.review_profile(pid)
    task = tasks.enqueue(pid, 'support_check', {})
    project = security.require_project(pid)
    package = db.one('SELECT * FROM rule_packages WHERE id=?', (project['rule_package_id'],))
    rules = db.loads(package['rules']);rules[0]['source_id'] = 'missing-rule-original'
    db.execute('UPDATE rule_packages SET rules=? WHERE id=?', (db.dumps(rules), package['id']))
    with pytest.raises(HTTPException, match='规则来源'):
        paper_review_identity.identity(task, [], profile)



def test_execution_metadata_change_reuses_report_with_auditable_new_snapshot_binding(manuscript,monkeypatch):
    tid,output=finish(manuscript)
    task=db.one('SELECT * FROM tasks WHERE id=?',(tid,))
    db.execute("UPDATE tasks SET status='running' WHERE id=?",(tid,))
    original_hash=output['paper_hash']
    output['paper_sections'][0]['manifest']['stable_block_cache_hit']='different execution metric'
    output['paper_hash']=paper.paper_hash(output)
    assert output['paper_hash']!=original_hash
    profile=db.loads(task['payload'])['whole_paper_review_profile_id']
    candidates=[{key:item.get(key) for key in ('section_id','title','document','text','manifest','revision_id','writing_quality')}
        for item in output['paper_sections']]
    identity=paper_review_identity.identity(task,candidates,profile)
    assert identity==output['whole_paper_review']['review_input_hash']
    monkeypatch.setattr(provider,'generate',lambda *a,**k:pytest.fail('metadata change sent another model request'))
    monkeypatch.setattr(paper_pipeline,'review',lambda *a,**k:pytest.fail('metadata change rebuilt the same review'))
    reused=paper._run_whole_paper_review(task,output,db.loads(task['payload']))
    assert reused['paper_hash']==output['paper_hash']
    assert reused['reuse']['source_paper_hash']==original_hash
    assert reused['reuse']['http_requests']==0
    output['whole_paper_review']=reused
    again=paper._run_whole_paper_review(task,output,db.loads(task['payload']))
    assert again['reuse']['source_paper_hash']==original_hash
