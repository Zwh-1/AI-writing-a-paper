import pytest
from test_paper_writing import manuscript, launch
from test_workbench import client
from app import db, model_routing


@pytest.mark.parametrize('explicit_primary', [False, True])
def test_resume_only_resets_backup_when_primary_is_selected(manuscript, explicit_primary):
    env = manuscript
    response = launch(env)
    assert response.status_code == 200, response.text
    tid = response.json()['id']
    before = db.one('SELECT payload FROM tasks WHERE id=?', (tid,))['payload']
    db.execute("UPDATE tasks SET status='failed',error='context budget' WHERE id=?", (tid,))
    payload = db.loads(before)
    model_routing._save_automatic_route({'id': tid, 'project_id': env['pid']}, payload, 2, 'safe connect failures')
    route_key = 'model_routing_task:' + tid
    saved_route = db.setting(route_key)
    body = {'provider_profile': 'primary'} if explicit_primary else {}
    resumed = env['client'].post(f'/api/v1/projects/{env["pid"]}/paper-writing/{tid}/resume', json=body)
    assert resumed.status_code == 200, resumed.text
    task = db.one('SELECT * FROM tasks WHERE id=?', (tid,))
    assert task['status'] == 'queued'
    assert task['id'] == tid
    assert db.loads(task['payload'])['ai_runtime'] == payload['ai_runtime']
    assert db.setting(route_key) == ({} if explicit_primary else saved_route)
    assert not db.rows('SELECT id FROM generation_runs')


def test_failed_resume_does_not_reset_automatic_route(manuscript):
    env = manuscript
    response = launch(env)
    assert response.status_code == 200, response.text
    tid = response.json()['id']
    db.execute("UPDATE tasks SET status='failed' WHERE id=?", (tid,))
    payload = db.loads(db.one('SELECT payload FROM tasks WHERE id=?', (tid,))['payload'])
    model_routing._save_automatic_route({'id': tid, 'project_id': env['pid']}, payload, 2, 'safe failure')
    route_key = 'model_routing_task:' + tid
    before = db.setting(route_key)
    result = env['client'].post(f'/api/v1/projects/{env["pid"]}/paper-writing/{tid}/resume',
                              json={'provider_profile': 'not-a-profile'})
    assert result.status_code == 422
    assert db.setting(route_key) == before


@pytest.mark.parametrize('role',['verify','draft'])
def test_resume_binds_explicit_current_project_review_profile(manuscript,role):
    from app.writing_agent import profiles
    env=manuscript;tid=launch(env).json()['id']
    db.execute("UPDATE tasks SET status='incomplete' WHERE id=?",(tid,))
    selected=profiles.create(env['pid'],{'role':role,'configuration':{'reasoning_effort':'low'}})
    before=db.one('SELECT payload FROM tasks WHERE id=?',(tid,))['payload']
    response=env['client'].post(f'/api/v1/projects/{env["pid"]}/paper-writing/{tid}/resume',
        json={'whole_paper_review_profile_id':selected['id']})
    assert response.status_code==(200 if role=='verify' else 422),response.text
    after=db.one('SELECT payload FROM tasks WHERE id=?',(tid,))['payload']
    if role=='verify':assert db.loads(after)['whole_paper_review_profile_id']==selected['id']
    else:assert after==before
    assert not db.rows('SELECT id FROM generation_runs')


@pytest.mark.parametrize('review_state',['failed','completed','completed_incomplete','adopted','changed_hash'])
def test_successful_candidate_only_resumes_unfinished_current_review(manuscript,review_state):
    from app import paper_writing
    env=manuscript;tid=launch(env).json()['id']
    result={'paper_sections':[],'complete':True,'whole_paper_review_required':True,
            'whole_paper_review':{'status':'completed' if review_state.startswith('completed') else 'failed'}}
    if review_state=='completed_incomplete':result['whole_paper_review']['coverage_complete']=False
    result['paper_hash']=paper_writing.paper_hash(result)
    if review_state=='adopted':result['adoption']={'draft':True}
    if review_state=='changed_hash':result['paper_hash']='obsolete'
    db.execute("UPDATE tasks SET status='succeeded',result=? WHERE id=?",(db.dumps(result),tid))
    before=db.rows('SELECT * FROM generation_runs')
    response=env['client'].post(f'/api/v1/projects/{env["pid"]}/paper-writing/{tid}/resume',json={})
    assert response.status_code==(200 if review_state in ('failed','completed_incomplete') else 409),response.text
    assert db.rows('SELECT * FROM generation_runs')==before


def test_resume_account_switch_requires_explicit_risk_ack_and_saves_immutable_record(manuscript):
    from app.writing_agent.common import unblob
    env=manuscript;tid=launch(env).json()['id']
    db.execute("UPDATE tasks SET status='budget_blocked' WHERE id=?",(tid,))
    endpoint=f'/api/v1/projects/{env["pid"]}/paper-writing/{tid}/resume'
    body={'acknowledge_account_switch_preserving_reservations':True,
          'account_switch_authorization_note':'用户指定官方连接，在现有预算内保留全部旧预留继续原论文。'}
    before=db.one('SELECT payload FROM tasks WHERE id=?',(tid,))['payload']
    rejected=env['client'].post(endpoint,json=body)
    assert rejected.status_code==422 and db.one('SELECT payload FROM tasks WHERE id=?',(tid,))['payload']==before
    accepted=env['client'].post(endpoint,json={**body,'acknowledge_possible_duplicate_charge':True})
    assert accepted.status_code==200,accepted.text
    payload=db.loads(db.one('SELECT payload FROM tasks WHERE id=?',(tid,))['payload'])
    record=unblob(payload['account_switch_ack_blob'])
    assert record['fee_settlement'] is False and record['reservations_released'] is False
    assert record['task_id']==tid and record['family_limit']==payload['budget_limit']
    assert not db.rows('SELECT id FROM generation_runs')
