"""An explicit native regeneration archives a pending draft, preserving saved work."""
from copy import deepcopy
import pytest
from test_workbench import client
from test_paper_writing import manuscript, finish
from app import db, paper_writing as paper, tasks
from app.writing_agent.common import blob, unblob


@pytest.fixture
def pending(manuscript):
    env=manuscript
    tid,full=finish(env)
    task=db.one('SELECT * FROM tasks WHERE id=?',(tid,));payload=db.loads(task['payload'])
    first_id,sid=payload['generation_order'][:2]
    first=next(row for row in full['paper_sections'] if row['section_id']==first_id)
    prior=next(row for row in full['paper_sections'] if row['section_id']==sid)
    checkpoint=blob({'section_id':sid,'stage':'candidate_quality_review',
        'candidate':{'paragraphs':[{'text':prior['text']}]},'input_manifest':{},
        'source_run_ids':[],'preparation_run_ids':[]})
    output=deepcopy(full)
    output.update(complete=False,completed_sections=1,paper_sections=[first],paper_hash=None,
                  completed_run_ids=[],whole_paper_review={},review={})
    output['writing_candidate_checkpoint']={'section_id':sid,'stage':'candidate_quality_review',
        'candidate_blob':checkpoint,'status':'incomplete','quality_verified':False}
    output['writing_flow_checkpoint']=deepcopy(output['writing_candidate_checkpoint'])
    output['pending_chapter_candidate']={'section_id':sid,'text':prior['text'],'status':'pending_review'}
    paper.checkpoint(tid,output)
    db.execute("UPDATE tasks SET status='failed',error=? WHERE id=?",('CANDIDATE_REVALIDATION_REQUIRED',tid))
    return env,tid,payload,output,sid,checkpoint


def endpoint(env,tid):
    return f'/api/v1/projects/{env["pid"]}/paper-writing/{tid}/regenerate-pending'


def request(sid,checkpoint):
    return {'section_id':sid,'checkpoint_blob':checkpoint,
        'acknowledge_possible_duplicate_charge':True,'reason':'补读作者原稿后，需按新来源范围重新生成待审章节。'}


def test_native_regeneration_archives_candidate_and_keeps_saved_chapter(pending):
    env,tid,payload,output,sid,checkpoint=pending
    runs=db.rows('SELECT * FROM generation_runs WHERE task_id=? ORDER BY id',(tid,))
    response=env['client'].post(endpoint(env,tid),json=request(sid,checkpoint))
    assert response.status_code==200,response.text
    current=db.one('SELECT * FROM tasks WHERE id=?',(tid,));result=db.loads(current['result'])
    archived=unblob(response.json()['previous_state_blob'])
    assert archived=={'task_payload':payload,'task_result':output}
    assert result['paper_sections']==output['paper_sections']
    assert not any(k in result for k in ('writing_candidate_checkpoint','writing_flow_checkpoint','pending_chapter_candidate'))
    assert current['status']=='failed' and not db.rows('SELECT * FROM revisions')
    assert db.loads(current['payload'])['generation_intent_revision']==1
    assert db.loads(current['payload'])['budget_limit']==payload['budget_limit']
    assert db.rows('SELECT * FROM generation_runs WHERE task_id=? ORDER BY id',(tid,))==runs
    again=env['client'].post(endpoint(env,tid),json=request(sid,checkpoint))
    assert again.status_code==200 and again.json()['idempotent_replay']
    assert db.loads(db.one('SELECT payload FROM tasks WHERE id=?',(tid,))['payload'])['generation_intent_revision']==1


@pytest.mark.parametrize('change',['no_ack','wrong_hash','completed_section','active'])
def test_unapproved_stale_or_active_candidate_cannot_be_reset(pending,change):
    env,tid,payload,output,sid,checkpoint=pending
    body=request(sid,checkpoint)
    if change=='no_ack':body['acknowledge_possible_duplicate_charge']=False
    elif change=='wrong_hash':body['checkpoint_blob']='0'*64
    elif change=='completed_section':body['section_id']=payload['generation_order'][0]
    elif change=='active':db.execute("UPDATE tasks SET status='running' WHERE id=?",(tid,))
    response=env['client'].post(endpoint(env,tid),json=body)
    assert response.status_code in (409,422)
    assert db.loads(db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result'])==output


def test_native_resume_generates_remaining_chapters_with_new_intent(pending):
    env,tid,payload,output,sid,checkpoint=pending
    assert env['client'].post(endpoint(env,tid),json=request(sid,checkpoint)).status_code==200
    response=env['client'].post(f'/api/v1/projects/{env["pid"]}/paper-writing/{tid}/resume',
        json={'acknowledge_possible_duplicate_charge':True,'provider_profile':'primary'})
    assert response.status_code==200,response.text
    assert tasks.run_one()
    current=db.one('SELECT * FROM tasks WHERE id=?',(tid,))
    assert current['status']=='succeeded',current['error']
    result=db.loads(current['result'])
    assert result['complete'] and len(result['paper_sections'])==len(payload['generation_order'])
    saved=next(row for row in result['paper_sections'] if row['section_id']==output['paper_sections'][0]['section_id'])
    assert saved['text']==output['paper_sections'][0]['text']
    new=[row for row in db.rows('SELECT manifest FROM generation_runs WHERE task_id=?',(tid,))
         if db.loads(row['manifest']).get('generation_intent_revision')==1]
    assert new and sum(c.get('section',{}).get('kind')=='introduction' for c in env['calls'])==1
