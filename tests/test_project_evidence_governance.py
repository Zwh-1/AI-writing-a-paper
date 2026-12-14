from app import db
from test_workbench import client, project
from app.writing_agent.common import blob
from test_workbench import project


def snapshot_for(pid):
    rid=db.uid(); sid=db.uid(); path='backend/src/app.ts'; raw=b'export function run() { return true }\n'; sha=__import__('hashlib').sha256(raw).hexdigest()
    db.execute('INSERT INTO repository_bindings VALUES(?,?,?,?,?,?,?)',(rid,pid,'C:/fixture', '{}',1,'local_only',db.now()))
    manifest=blob({'schema':'repository.v1','coverage':'complete','files':[{'path':path,'sha256':sha}],'gaps':[],'excluded':[]})
    db.execute('INSERT INTO repository_snapshots VALUES(?,?,?,?,?,?,?,?,?,?)',(sid,pid,rid,'git_commit','ready',manifest,'manifest-hash','abc123','{}',db.now()))
    db.execute('INSERT INTO repository_snapshot_files VALUES(?,?,?,?,?,?,?)',(sid,path,sha,'utf-8',None,'syntax_indexed','{}'))
    return sid


def test_source_scope_decisions_are_idempotent_and_project_scoped(client):
    pid=project(client); sid=snapshot_for(pid)
    r=client.get(f'/api/v1/projects/{pid}/source-scope/{sid}')
    assert r.status_code==200 and r.json()['counts']['pending']==1
    r=client.post(f'/api/v1/projects/{pid}/source-scope/{sid}/decisions',json={'decisions':[{'relative_path':'backend/src/app.ts','decision':'include'}]})
    assert r.status_code==200 and r.json()['counts']['include']==1
    r=client.post(f'/api/v1/projects/{pid}/source-scope/{sid}/decisions',json={'decisions':[{'relative_path':'backend/src/app.ts','decision':'exclude','note':'无关'}]})
    assert r.status_code==200 and r.json()['counts']['exclude']==1
    blocked=client.get(f'/api/v1/projects/{pid}/snapshots/{sid}/content?path=backend%2Fsrc%2Fapp.ts')
    assert blocked.status_code==409


def test_runtime_fact_and_claim_review_keep_evidence_levels_separate(client):
    pid=project(client); sid=snapshot_for(pid)
    r=client.post(f'/api/v1/projects/{pid}/project-evidence/runtime',json={'snapshot_id':sid,'run_id':'run-1','command_or_operation':'pytest -q','environment':{'python':'3.12'},'result_status':'succeeded','result':{'exit_code':0},'artifact_refs':[],'executor':'author'})
    assert r.status_code==200,r.text; runtime=r.json(); assert runtime['verification_status']=='declared'
    r=client.post(f'/api/v1/projects/{pid}/project-evidence/facts',json={'snapshot_id':sid,'question':'入口如何执行？','card_kind':'fact','packet':{'statement':'入口存在静态实现','fact_type':'static_implementation','verification_status':'human_reviewed','limitations':['未覆盖外部服务']}})
    assert r.status_code==200,r.text; card=r.json(); assert card['packet']['fact_type']=='static_implementation'
    r=client.patch(f'/api/v1/projects/{pid}/project-evidence/facts/{card["card_id"]}/review',json={'status':'accepted','reviewer':'author'})
    assert r.status_code==200 and r.json()['status']=='accepted'
    r=client.post(f'/api/v1/projects/{pid}/claims',json={'claim_key':'test-run','kind':'test','proposition':{'statement':'测试通过'},'evidence':[{'evidence_id':runtime['evidence_id'],'relation':'supports'}]})
    assert r.status_code==200,r.text; claim=r.json()
    r=client.patch(f'/api/v1/projects/{pid}/project-evidence/claims/{claim["id"]}/review',json={'status':'supported','evidence':[{'evidence_id':runtime['evidence_id'],'status':'supported'}]})
    assert r.status_code==200,r.text; assert r.json()['review']['status']=='supported'
    report=client.get(f'/api/v1/projects/{pid}/project-evidence/consistency?snapshot_id={sid}')
    assert report.status_code==200 and any(x['code']=='TEST_PASS_WITHOUT_RUNTIME_EVIDENCE' for x in report.json()['issues']),report.json()


def test_runtime_claimed_observation_requires_project_artifact(client):
    pid=project(client)
    r=client.post(f'/api/v1/projects/{pid}/project-evidence/runtime',json={'run_id':'unproven','command_or_operation':'pytest -q','result_status':'succeeded','verification_status':'observed'})
    assert r.status_code==422 and r.json()['detail']['code']=='RUNTIME_PROOF_REQUIRED'

def test_runtime_requires_explicit_outcome(client):
    pid=project(client)
    r=client.post(f'/api/v1/projects/{pid}/project-evidence/runtime',json={'run_id':'unknown','command_or_operation':'run'})
    assert r.status_code==422

def test_review_history_preserves_original_and_correction(client):
    pid=project(client); sid=snapshot_for(pid)
    created=client.post(f'/api/v1/projects/{pid}/project-evidence/facts',json={'snapshot_id':sid,'question':'审阅历史问题','packet':{'statement':'原始表述'}})
    assert created.status_code==200,created.text; card=created.json()
    first=client.patch(f'/api/v1/projects/{pid}/project-evidence/facts/{card["card_id"]}/review',json={'status':'needs_revision','note':'补证'})
    assert first.status_code==200,first.text
    second=client.patch(f'/api/v1/projects/{pid}/project-evidence/facts/{card["card_id"]}/review',json={'status':'accepted','correction':{'statement':'修正表述'}})
    assert second.status_code==200,second.text
    history=second.json()['review_history']
    assert len(history)==2 and history[0]['decision']=='needs_revision' and history[1]['decision']=='accepted'
    event=db.one('SELECT original_packet_json,correction_packet_json FROM project_fact_card_review_events WHERE card_id=? ORDER BY created_at DESC LIMIT 1',(card['card_id'],))
    assert db.loads(event['original_packet_json'],{})['statement']=='原始表述'
    assert db.loads(event['correction_packet_json'],{})['statement']=='修正表述'
