"""Duplicate button/API requests must keep paid task identities and checkpoints."""
from copy import deepcopy

import pytest
from test_workbench import client  # noqa: F401
from test_paper_writing import manuscript, launch  # noqa: F401
from app import db, documents, paper_writing as paper, tasks
from app.ai_runtime import policy


def saved_candidate(env, status='failed', complete=False):
    response = launch(env)
    assert response.status_code == 200, response.text
    tid = response.json()['id']
    sections = env['sections'] if complete else [env['sections'][2]]
    items = []
    for section in sections:
        text = section['title'] + '已完成并保存的候选。'
        items.append({'section_id': section['id'], 'title': section['title'],
            'kind': section['kind'], 'position': section['position'],
            'document': documents.text_document(text), 'text': text, 'manifest': {},
            'base_revision_id': None})
    output = {'schema': paper.VERSION, 'paper_sections': items, 'complete': complete,
              'completed_sections': len(items), 'completed_run_ids': [], 'total_sections': len(env['sections'])}
    if complete:
        output['paper_hash'] = paper.paper_hash(output)
    db.execute('UPDATE tasks SET status=?,result=? WHERE id=?', (status, db.dumps(output), tid))
    return tid, output


@pytest.mark.parametrize('status', ['failed', 'cancelled', 'budget_blocked', 'incomplete', 'outcome_unknown'])
def test_repeated_generation_returns_existing_stopped_checkpoint(manuscript, status):
    tid, output = saved_candidate(manuscript, status)
    repeated = launch(manuscript)
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()['id'] == tid and repeated.json()['requires_resume'] is True
    assert repeated.json()['restart_avoided'] is True
    assert db.one("SELECT COUNT(*) n FROM tasks WHERE kind='write_paper'")['n'] == 1
    assert db.loads(db.one('SELECT result FROM tasks WHERE id=?', (tid,))['result']) == output
    assert not db.rows('SELECT * FROM generation_runs')


def test_explicit_new_generation_is_separate_and_preserves_old_candidate(manuscript):
    tid, output = saved_candidate(manuscript)
    response = launch(manuscript, force_new_generation=True)
    assert response.status_code == 200, response.text
    assert response.json()['id'] != tid
    assert response.json()['payload']['force_new_generation'] is True
    assert db.loads(db.one('SELECT result FROM tasks WHERE id=?', (tid,))['result']) == output


def recheck(env, tid, output, **fields):
    return env['client'].post(f'/api/v1/projects/{env["pid"]}/paper-writing/{tid}/recheck',
        json={'paper_hash': output['paper_hash'], **fields})


def mark_review_complete(task_id, output):
    from app.paper_review_identity import identity
    task = db.one('SELECT * FROM tasks WHERE id=?', (task_id,))
    profile = db.loads(task['payload'])['whole_paper_review_profile_id']
    candidates = [{key: row.get(key) for key in
        ('section_id', 'title', 'document', 'text', 'manifest', 'revision_id', 'writing_quality')}
        for row in output['paper_sections']]
    run_id = db.uid()
    db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,cost,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
        (run_id, task_id, task['project_id'], 'completed', 'synthetic', 'openai', '{}', 0, db.now()))
    whole = {'status': 'completed', 'coverage_complete': True, 'paper_hash': output['paper_hash'],
             'run_ids': [run_id], 'review_input_hash': identity(task, candidates, profile)}
    from app.writing_agent.verification import save_run
    whole['verification_run_id'] = save_run(task['project_id'], None, 'paper_review', {}, deepcopy(whole))
    db.execute("UPDATE tasks SET status='succeeded',result=? WHERE id=?", (db.dumps({'whole_paper_review': whole}), task_id))


def test_repeated_recheck_uses_same_queued_and_completed_task(manuscript):
    tid, output = saved_candidate(manuscript, 'succeeded', complete=True)
    first = recheck(manuscript, tid, output)
    assert first.status_code == 200, first.text
    second = recheck(manuscript, tid, output)
    assert second.status_code == 200 and second.json()['id'] == first.json()['id']
    mark_review_complete(first.json()['id'], output)
    before = db.one('SELECT COUNT(*) n FROM generation_runs')['n']
    third = recheck(manuscript, tid, output)
    assert third.status_code == 200 and third.json()['id'] == first.json()['id']
    assert third.json()['status'] == 'succeeded'
    assert db.one("SELECT COUNT(*) n FROM tasks WHERE kind='write_paper_review'")['n'] == 1
    assert db.one('SELECT COUNT(*) n FROM generation_runs')['n'] == before


@pytest.mark.parametrize('status', ['failed', 'cancelled', 'budget_blocked', 'incomplete', 'succeeded'])
def test_failed_review_requeues_original_task_with_its_partial_results(manuscript, status):
    tid, output = saved_candidate(manuscript, 'succeeded', complete=True)
    first = recheck(manuscript, tid, output)
    rid = first.json()['id']
    partial = {'whole_paper_review': {'status': 'failed', 'coverage_complete': False, 'chunks': [{'section_id': 'completed-scope'}]}}
    db.execute('UPDATE tasks SET status=?,attempt=2,result=?,error=? WHERE id=?',
        (status, db.dumps(partial), 'synthetic stopped request', rid))
    repeated = recheck(manuscript, tid, output)
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()['id'] == rid and repeated.json()['status'] == 'queued'
    assert db.loads(db.one('SELECT result FROM tasks WHERE id=?', (rid,))['result']) == partial
    assert db.one("SELECT COUNT(*) n FROM tasks WHERE kind='write_paper_review'")['n'] == 1


def test_review_creation_inherits_original_frozen_protocol_and_layout(manuscript):
    tid, output = saved_candidate(manuscript, 'succeeded', complete=True)
    source = db.one('SELECT * FROM tasks WHERE id=?', (tid,))
    old_protocol = deepcopy(policy.frozen(source))
    policy.save({'new_task_engine': 'legacy', 'new_task_quality': 'legacy', 'max_parallel_checks': 1})
    response = recheck(manuscript, tid, output)
    assert response.status_code == 200, response.text
    child = db.one('SELECT * FROM tasks WHERE id=?', (response.json()['id'],))
    assert policy.frozen(child) == old_protocol
    original = db.loads(source['payload']);body = db.loads(child['payload'])
    for key in ('prompt_layout_version', 'model_view_version', 'verification_scope_version', 'revision_protocol_version'):
        assert body[key] == original[key]


@pytest.mark.parametrize('status', ['outcome_unknown', 'failed', 'incomplete'])
def test_unresolved_review_cannot_be_bypassed_by_new_task(manuscript, status):
    tid, output = saved_candidate(manuscript, 'succeeded', complete=True)
    first = recheck(manuscript, tid, output);rid = first.json()['id']
    db.execute('UPDATE tasks SET status=? WHERE id=?', (status, rid))
    db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,created_at) VALUES(?,?,?,?,?,?,?,?)',
        (db.uid(), rid, manuscript['pid'], 'outcome_unknown', 'fixture', 'openai', '{}', db.now()))
    for extra in ({}, {'force_review': True}):
        blocked = recheck(manuscript, tid, output, **extra)
        assert blocked.status_code == 409, blocked.text
    assert db.one("SELECT COUNT(*) n FROM tasks WHERE kind='write_paper_review'")['n'] == 1


def test_force_review_creates_explicit_new_task_after_completed_one(manuscript):
    tid, output = saved_candidate(manuscript, 'succeeded', complete=True)
    first = recheck(manuscript, tid, output)
    mark_review_complete(first.json()['id'], output)
    forced = recheck(manuscript, tid, output, force_review=True)
    assert forced.status_code == 200 and forced.json()['id'] != first.json()['id']
    assert db.loads(forced.json()['payload'])['force_review'] is True


def test_changed_research_brief_does_not_block_a_new_generation_with_old_task(manuscript):
    tid, _ = saved_candidate(manuscript)
    changed = manuscript['client'].patch(f'/api/v1/projects/{manuscript["pid"]}',
        json={'brief': {'question': '新的研究问题与范围。'}})
    assert changed.status_code == 200
    response = launch(manuscript)
    assert response.status_code == 200, response.text
    assert response.json()['id'] != tid


def test_complete_task_with_changed_review_inputs_is_requeued_at_same_id(manuscript):
    tid, output = saved_candidate(manuscript, 'succeeded', complete=True)
    first = recheck(manuscript, tid, output)
    rid = first.json()['id'];mark_review_complete(rid, output)
    output['paper_sections'][0]['writing_quality'] = {'semantic': {'status': 'needs_review'}}
    db.execute('UPDATE tasks SET result=? WHERE id=?', (db.dumps(output), tid))
    repeated = recheck(manuscript, tid, output)
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()['id'] == rid and repeated.json()['status'] == 'queued'


def test_preflight_distinguishes_stopped_history_from_active_generation(manuscript):
    tid, output = saved_candidate(manuscript)
    url = f'/api/v1/projects/{manuscript["pid"]}/paper-writing/preflight'
    stopped = manuscript['client'].get(url).json()
    assert stopped['latest_task_id'] == tid
    assert stopped['active_task_id'] is None
    assert stopped['can_start'] is True
    db.execute("UPDATE tasks SET status='queued' WHERE id=?", (tid,))
    active = manuscript['client'].get(url).json()
    assert active['active_task_id'] == tid
    assert db.loads(db.one('SELECT result FROM tasks WHERE id=?', (tid,))['result']) == output


def test_explicit_new_generation_cannot_silently_reuse_running_task(manuscript):
    first = launch(manuscript)
    assert first.status_code == 200, first.text
    response = launch(manuscript, force_new_generation=True)
    assert response.status_code == 409, response.text
    assert '已有整篇写作任务正在执行' in response.text
    assert db.one("SELECT COUNT(*) n FROM tasks WHERE kind='write_paper'")['n'] == 1


def test_explicit_new_generation_retries_keep_new_identity(manuscript):
    tid, output = saved_candidate(manuscript)
    c, pid = manuscript['client'], manuscript['pid']
    preview = c.get(f'/api/v1/projects/{pid}/paper-writing/preflight').json()
    body = {'instruction': '保持全篇术语和研究范围一致。',
            'outline_revision': preview['outline_revision'],
            'section_versions': preview['section_versions'], 'force_new_generation': True}
    url = f'/api/v1/projects/{pid}/paper-writing'
    first = c.post(url, json=body, headers={'Idempotency-Key': 'explicit-new-retry'})
    second = c.post(url, json=body, headers={'Idempotency-Key': 'explicit-new-retry'})
    assert first.status_code == second.status_code == 200
    assert first.json()['id'] == second.json()['id'] != tid
    assert db.one("SELECT COUNT(*) n FROM tasks WHERE kind='write_paper'")['n'] == 2
    assert db.loads(db.one('SELECT result FROM tasks WHERE id=?', (tid,))['result']) == output
    assert not db.rows('SELECT * FROM generation_runs')
