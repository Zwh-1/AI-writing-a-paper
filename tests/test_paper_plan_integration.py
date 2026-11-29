"""Exercise the real worker/ledger and full-paper bridge with synthetic models."""
from copy import deepcopy
import pytest
from fastapi import HTTPException
from test_workbench import client,project,section,manual_package,file
from test_paper_plans import setup_plan,raw_plan,expect
from app import db,provider,security,tasks,documents,paper_plans as plans,paper_plan_runtime as runtime
from app.paper_plan_models import COMPILER
from app.writing_agent.common import digest


def configured(pid,monkeypatch):
 db.set_setting('expense_policy:'+pid,{'require_pricing_basis':False,'block_on_unresolved':False})
 db.set_setting('provider',{**provider.config(),'model':'plan-test-model','context_limit':200000,'max_output_tokens':4096,'input_price':1.,'output_price':4.})
 db.set_setting('ai_cache_policy',{'new_task_prompt_layout':'legacy'})
 monkeypatch.setattr(provider,'get_key',lambda:'plan-test-key')
 monkeypatch.setattr(security,'get_key',lambda *a,**k:'plan-test-key')


def test_real_planning_worker_records_stages_and_resumes_without_rebilling(client,monkeypatch):
 pid=project(client);manual_package(client,pid);sid=section(client,pid);configured(pid,monkeypatch)
 calls=[];data=raw_plan(sid)
 structure={k:data[k] for k in ('research_question','work_scope','abstract_plan','nodes')};structure=deepcopy(structure);structure['nodes'][0]['task_ids']=[]
 detail={k:data[k] for k in ('tasks','requirements','visuals','preparations','edges')}
 def generate(system,user,images=None):
  request=db.loads(user,{});name=request.get('schema',{}).get('title');calls.append(name)
  if name=='Structure':answer=structure
  elif name=='Detail':answer=detail
  elif name=='Calibration':answer={'edges':[],'explanation':'合成案例没有额外正文依赖'}
  elif name=='SemanticReview':answer={'coverage_complete':True,'findings':[],'bindings':[],'summary':'合成夹具核对当前范围与分工'}
  else:raise AssertionError('unexpected planning request '+str(request)[:300])
  return {'text':db.dumps(answer),'usage':{},'cost':.001,'remote_id':'synthetic-plan','request_hash':'synthetic-plan'}
 monkeypatch.setattr(provider,'generate',generate)
 response=client.post(f'/api/v1/projects/{pid}/paper-plans',json={'budget_limit':2,'instruction':'仅规划静态设计'})
 assert response.status_code==200,response.text
 task=response.json();assert tasks.run_one(task['id'])
 finished=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
 assert finished['status']=='succeeded',finished['error']
 result=db.loads(finished['result'],{});plan=plans.get(pid,result['plan_revision'])
 assert plan['state']=='validated' and len(calls)==5
 assert len(db.rows('SELECT * FROM generation_runs WHERE task_id=?',(task['id'],)))==5
 accepted=client.post(f'/api/v1/projects/{pid}/paper-plans/{plan["id"]}/accept',json={'expected_head':None})
 assert accepted.status_code==200,accepted.text
 assert plans.validate_current(pid)['id']==plan['id']
 assert documents.current(security.require_section(sid)) is None


def test_bootstrap_does_not_overwrite_accepted_plan_core_or_contracts(client):
 from app.writing_agent.contracts import bootstrap_project
 pid,sid,plan=setup_plan(client)
 before=plans.basis(pid)
 result=bootstrap_project(pid)
 assert result['paper_plan_revision']==plan['id']
 assert plans.basis(pid)==before
 assert plans.validate_current(pid)


def test_wire_gate_rejects_directory_payload_and_missing_original_text(client):
 from app.writing_agent import evidence
 pid,sid,plan=setup_plan(client);f=file(client,pid)
 source=db.one('SELECT * FROM sources WHERE file_id=?',(f['id'],))
 item=evidence.create(pid,{'kind':'material_observation','origin_type':'source','origin_id':source['id']})
 ref={'revision_id':plan['id'],'section_id':sid,'semantic_hash':runtime.semantic_hash(plan,sid),'required_evidence_ids':[item['id']]}
 expect('PLAN_CONTEXT_INCOMPLETE',lambda:runtime.validate_wire(pid,{'paper_plan':ref},db.dumps({'id':item['id'],'text':'只有目录'})))
 runtime.validate_wire(pid,{'paper_plan':ref},db.dumps({'nested':{'alias':'E1','original':item['payload']['text']}}))


def test_coverage_does_not_pass_when_reviewer_omits_scope_or_finds_extra_claim(client,monkeypatch):
 from app import writing_flow
 pid,sid,plan=setup_plan(client);task=tasks.enqueue(pid,'write',{'section_id':sid})
 context={};manifest={};runtime.attach_context(task,security.require_section(sid),context,manifest)
 doc=documents.normalize(documents.text_document('职责划分具有条件限制。'));nid=doc['content'][0]['attrs']['nodeId']
 monkeypatch.setattr(writing_flow,'_cached_call',lambda *a,**k:{'text':db.dumps({'items':[{'task_id':'t1','status':'covered','node_ids':[nid],'reason':'回答了任务'}],'summary':'未确认完整检查范围'})})
 runtime.review_document(task,security.require_section(sid),doc,context,manifest)
 expect('PLAN_COVERAGE_STALE',lambda:runtime.validate_coverage(pid,doc,manifest))


def test_cancelled_stage_cannot_publish_late_result(client,monkeypatch):
 from app.paper_plan_generation import call
 from app import writing_flow
 pid=project(client);configured(pid,monkeypatch)
 task=tasks.enqueue(pid,'paper_plan',{'budget_limit':2,'max_plan_requests':5})
 def late(*a,**k):
  db.execute('UPDATE tasks SET cancel_requested=1 WHERE id=?',(task['id'],))
  return {'text':'late result'}
 monkeypatch.setattr(writing_flow,'_cached_call',late)
 with pytest.raises(InterruptedError):call(task,'example',{}, {})
 assert 'example:0' not in db.loads(db.one('SELECT result FROM tasks WHERE id=?',(task['id'],))['result'],{}).get('plan_stages',{})


def test_existing_heading_is_not_duplicated_and_receives_its_own_tasks(client):
 pid,sid,plan=setup_plan(client)
 doc=documents.normalize({'type':'doc','content':[{'type':'heading','attrs':{'level':2},'content':[{'type':'text','text':'模块责任'}]},{'type':'paragraph','content':[{'type':'text','text':'旧说明'}]}]})
 saved=client.put(f'/api/v1/sections/{sid}/content',json={'base_revision_id':None,'document':doc}).json()
 original=db.loads(saved['document'],{});heading=original['content'][0]
 value=deepcopy(plan['content']);value['nodes'].append({'id':'sub','section_id':sid,'title':'模块责任','kind':'body','parent_id':'n1','heading_node_id':heading['attrs']['nodeId'],'purpose':'说明模块责任','task_ids':['subtask']})
 value['tasks'].append({**value['tasks'][0],'id':'subtask','node_id':'sub'})
 candidate=plans.create(pid,value,parent=plan['id']);plans.record_review(pid,candidate['id'],{'coverage_complete':True,'bindings':[],'findings':[],'summary':'核对小节归属'})
 plans.accept(pid,candidate['id'],plan['id'],'headings')
 task=tasks.enqueue(pid,'write',{'section_id':sid});section_=security.require_section(sid)
 generated=documents.normalize({'type':'doc','content':[{'type':'paragraph','content':[{'type':'text','text':'根导语'}]},heading,{'type':'paragraph','content':[{'type':'text','text':'新模块责任说明'}]}]})
 ids=[generated['content'][0]['attrs']['nodeId'],generated['content'][2]['attrs']['nodeId']]
 manifest={};runtime.attach_context(task,section_,{},manifest)
 arranged=runtime.arrange_document(task,section_,generated,{'paragraphs':[{'plan_task_ids':['t1']},{'plan_task_ids':['subtask']}]},ids,manifest)
 assert [n['type'] for n in arranged['content']]==['paragraph','heading','paragraph']
 assert arranged['content'][1]['attrs']['nodeId']==heading['attrs']['nodeId']
 assert len([n for n in arranged['content'] if n['type']=='heading'])==1


def test_result_dependency_scope_hash_changes_when_consumed_producer_changes(client):
 pid,sid,plan=setup_plan(client,accept=False);sid2=section(client,pid)
 value=deepcopy(plan['content']);value['nodes'].append({**value['nodes'][0],'id':'n2','section_id':sid2,'task_ids':['t2']});value['tasks'].append({**value['tasks'][0],'id':'t2','node_id':'n2'})
 value['edges']=[{'producer':'t1','consumer':'t2','relation':'uses_plan','consumed_fields':['question']}]
 candidate=plans.create(pid,value);before=runtime.semantic_hash(candidate,sid2)
 candidate['content']['tasks'][0]['question']='不同的上游设计问题'
 assert runtime.semantic_hash(candidate,sid2)!=before

from test_paper_writing import manuscript,launch


def test_accepted_plan_drives_full_manuscript_and_atomic_draft_adoption(manuscript,monkeypatch):
 env=manuscript;pid=env['pid'];configured(pid,monkeypatch)
 original=env['generate'];coverage_calls=[]
 def generate(system,user,images=None):
  request=db.loads(user,{})
  if request.get('schema',{}).get('title')=='CoverageReview':
   coverage_calls.append(request)
   ids=[n['attrs']['nodeId'] for n in documents.nodes(request['document']) if n.get('type')=='paragraph']
   answer={'coverage_complete':True,'items':[{'task_id':t['id'],'status':'covered','node_ids':ids,'reason':'合成模型核对了此任务对应的实际正文'} for t in request['tasks']],
       'findings':[],'summary':'合成覆盖夹具，仅证明执行机制'}
   return {'text':db.dumps(answer),'usage':{},'cost':.001,'remote_id':'synthetic-coverage','request_hash':'synthetic-coverage'}
  return original(system,user,images)
 monkeypatch.setattr(provider,'generate',generate)
 first=raw_plan(env['sections'][0]['id']);first['nodes']=[];first['tasks']=[]
 for i,sec in enumerate(env['sections']):
  n,t='node'+str(i),'task'+str(i)
  first['nodes'].append({'id':n,'section_id':sec['id'],'title':sec['title'],'kind':sec['kind'],'purpose':'说明本章已知的研究范围，不虚构结果','task_ids':[t]})
  first['tasks'].append({'id':t,'node_id':n,'question':'说明本节研究范围及限定','required_points':['保留范围与限制'],'acceptance':['内容与本节职责一致'],'words_min':50,'words_max':150})
 plan=plans.create(pid,first);plans.record_review(pid,plan['id'],{'coverage_complete':True,'bindings':[],'findings':[],'summary':'合成全文计划审查'})
 plans.accept(pid,plan['id'],None,'full-paper')
 response=launch(env);assert response.status_code==200,response.text
 tid=response.json()['id'];assert tasks.run_one(tid)
 live=db.one('SELECT * FROM tasks WHERE id=?',(tid,));assert live['status']=='succeeded',live['error']
 output=db.loads(live['result'],{});assert len(output['paper_sections'])==len(env['sections'])
 assert len(coverage_calls)==len(env['sections'])
 assert all(s['manifest'].get('paper_plan_coverage') for s in output['paper_sections'])
 accepted=env['client'].post(f'/api/v1/projects/{pid}/paper-writing/{tid}/accept',json={'reviewed':True,'accept_policy':'draft','paper_hash':output['paper_hash']})
 assert accepted.status_code==200,accepted.text
 assert all(security.require_section(s['id'])['current_revision_id'] for s in env['sections'])


def test_implicit_summary_dependency_is_checked_before_adoption(client):
 pid,sid,plan=setup_plan(client,accept=False)
 sid2=section(client,pid);value=deepcopy(plan['content'])
 value['nodes'].append({**value['nodes'][0],'id':'abstract-node','section_id':sid2,'kind':'abstract','task_ids':['abstract-task']})
 value['tasks'].append({**value['tasks'][0],'id':'abstract-task','node_id':'abstract-node'})
 value['edges']=[{'producer':'abstract-task','consumer':'t1','relation':'follows_output'}]
 expect('PLAN_DEPENDENCY_CYCLE',lambda:plans.create(pid,value))


def test_resume_preserves_task_id_paid_stages_and_shared_budget(client):
 from app.paper_plan_recovery import resume
 pid=project(client)
 task=tasks.enqueue(pid,'paper_plan',{'budget_limit':2,'planning_budget_scope_id':'scope'})
 saved={'plan_stages':{'chapter:0':{'response':{'text':'paid original'},'input_hash':'original'}},'planning_timing':{'elapsed_seconds':30}}
 db.execute("UPDATE tasks SET status='failed',result=? WHERE id=?",(db.dumps(saved),task['id']))
 result=resume(pid,task['id'],{})
 assert result['id']==task['id'] and result['attempt']==task['attempt']+1
 assert db.loads(result['result'],{})==saved
 assert db.loads(result['payload'],{})['planning_budget_scope_id']=='scope'


def test_unknown_plan_request_cannot_be_retried_by_clone(client):
 from app.paper_plan_recovery import resume
 pid=project(client);task=tasks.enqueue(pid,'paper_plan',{})
 db.execute("UPDATE tasks SET status='outcome_unknown' WHERE id=?",(task['id'],))
 db.execute("INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,reserved,created_at) VALUES(?,?,?,'sent','synthetic','openai','{}',1,?)",('unknown',task['id'],pid,db.now()))
 expect('PLAN_REMOTE_OUTCOME_UNKNOWN',lambda:resume(pid,task['id'],{'acknowledge_possible_duplicate_charge':True}))
 assert db.one('SELECT COUNT(*) AS n FROM tasks WHERE project_id=?',(pid,))['n']==1


def test_new_projects_require_plan_before_any_new_writing_task(client):
 response=client.post('/api/v1/projects',json={'title':'新协议默认行为'})
 assert response.status_code==200
 pid=response.json()['id'];assert db.setting('paper_plan_required:'+pid) is True
 expect('PLAN_NOT_ACCEPTED',lambda:tasks.enqueue(pid,'write',{'section_id':'not-created'}))
 pending=tasks.enqueue(pid,'write_paper',{})
 assert db.loads(pending['payload'],{}).get('paper_plan_pending') is True
 assert tasks.run_one(pending['id'])
 blocked=db.one('SELECT status,error FROM tasks WHERE id=?',(pending['id'],))
 assert blocked['status']=='failed' and 'PLAN_NOT_ACCEPTED' in blocked['error']
 expect('PLAN_NOT_ACCEPTED',lambda:tasks.enqueue(pid,'agent_step',{}))
 assert not db.rows('SELECT * FROM generation_runs WHERE project_id=?',(pid,))

from test_writing_flow_integration import writing_project,response as writing_response


def test_standard_plan_pipeline_reads_originals_and_completes_required_reviews(writing_project,monkeypatch):
 from app import paper_writing as paper
 from app.paper_generation_policy import enabled
 from test_paper_delivery_pipeline import run_task
 env=writing_project;pid,sid=env['pid'],env['sid']
 data=raw_plan(sid);data['tasks'][0].update(question='说明文献中模块职责与维护性的关系，并保留适用边界',required_points=['据原文说明职责与维护性的关系'],acceptance=['保留原文范围与引用'])
 plan=plans.create(pid,data);plans.record_review(pid,plan['id'],{'coverage_complete':True,'bindings':[],'findings':[],'summary':'合成方案核对'})
 plans.accept(pid,plan['id'],None,'standard-plan')
 def transport(system,user,images=None):
  payload=db.loads(user,{})
  if payload.get('schema',{}).get('title')=='CoverageReview':
   assert payload['source_originals'] or payload['knowledge_units'] or payload['evidence']
   ids=[n['attrs']['nodeId'] for n in documents.nodes(payload['document']) if n['type']=='paragraph']
   return writing_response({'coverage_complete':True,'items':[{'task_id':'t1','status':'covered','node_ids':ids,'reason':'当前实际正文回答任务，引用原文并保留范围'}],'findings':[],'summary':'合成覆盖核对'})
  return env['transport'](system,user,images)
 monkeypatch.setattr(provider,'generate',transport)
 monkeypatch.setattr(paper,'_run_whole_paper_review',lambda *a:{'status':'completed','coverage_complete':True})
 from test_paper_generation_pipeline import launch
 tid=launch(env);queued=db.one('SELECT * FROM tasks WHERE id=?',(tid,));assert enabled(queued)
 finished=run_task(tid);assert finished['status']=='succeeded',finished['error']
 candidate=db.loads(finished['result'],{})['paper_sections'][0]
 assert candidate['delivery_review']['status']=='reviewed'
 assert candidate['manifest']['paper_plan_coverage']['covered'] is True


def test_legacy_goal_edit_creates_candidate_without_changing_active_contract(client):
 pid,sid,plan=setup_plan(client)
 before=security.require_section(sid)
 response=client.patch(f'/api/v1/sections/{sid}',json={'goal':'解释新的模块责任与适用边界','plan_revision':plan['id']})
 assert response.status_code==200,response.text
 assert response.json()['planning_change_pending'] is True
 assert security.require_section(sid)==before
 assert plans.current(pid)['id']==plan['id']
 candidate=plans.get(pid,response.json()['plan_candidate_id'])
 assert candidate['content']['nodes'][0]['purpose']=='解释新的模块责任与适用边界'
 assert plans.validate_current(pid)


def test_legacy_new_chapter_waits_for_plan_acceptance(client):
 pid,sid,plan=setup_plan(client)
 response=client.post(f'/api/v1/projects/{pid}/sections',json={'title':'补充分析','kind':'body','goal':'解释新问题的依据与限制','target_words':500,'plan_revision':plan['id']})
 assert response.status_code==200,response.text
 result=response.json();assert result['planning_change_pending']
 assert db.one('SELECT id FROM sections WHERE id=?',(result['id'],)) is None
 assert plans.validate_current(pid)


def test_plan_edits_reject_changed_active_head(client):
 pid,sid,plan=setup_plan(client)
 response=client.post(f'/api/v1/projects/{pid}/paper-plans/{plan["id"]}/changes',json={'content':plan['content'],'base_hash':plan['content_hash'],'expected_head':'old-head'})
 assert response.status_code==409 and response.json()['detail']['code']=='PLAN_VERSION_CONFLICT'


def test_known_credentials_are_blocked_before_transport(client,monkeypatch):
 from app.paper_plan_secrets import guard
 monkeypatch.setattr(security,'get_key',lambda *a,**k:'configured-private-secret-value')
 expect('SECRET_IN_CONTEXT',lambda:guard('原文中出现 configured-private-secret-value'))


def test_legacy_child_inherits_existing_protocol_without_bypassing_new_requests(client):
 from app.task_transitions import ownership
 pid=project(client);sid=section(client,pid);parent=tasks.enqueue(pid,'write_paper',{'budget_limit':1})
 db.execute("UPDATE tasks SET status='running' WHERE id=?",(parent['id'],))
 parent=db.one('SELECT * FROM tasks WHERE id=?',(parent['id'],));db.set_setting('paper_plan_required:'+pid,True)
 expect('PLAN_NOT_ACCEPTED',lambda:tasks.enqueue(pid,'write',{}))
 with ownership(parent):child=tasks.enqueue(pid,'write',{'section_id':sid})
 assert 'paper_plan_revision' not in db.loads(child['payload'],{})


def test_generated_task_identities_survive_model_renumbering():
 from app.paper_plan_identifiers import namespace
 from app.paper_plan_generation import Detail
 value=raw_plan('section-id');value['tasks'].append({**deepcopy(value['tasks'][0]),'id':'t2','question':'解释不同的异常边界'})
 detail=Detail.model_validate({k:value[k] for k in ('tasks','requirements','visuals','preparations','edges')}).model_dump()
 first=namespace(value['nodes'][0],detail)
 detail['tasks'].reverse()
 for i,task in enumerate(detail['tasks']):task['id']='temporary-'+str(i)
 second=namespace(value['nodes'][0],detail)
 assert {t['question']:t['id'] for t in first['tasks']}=={t['question']:t['id'] for t in second['tasks']}


@pytest.mark.parametrize('repair_valid',[True,False])
def test_planning_format_repair_is_bounded_and_preserves_completed_inputs(client,monkeypatch,repair_valid):
 from app.paper_plan_generation import Detail,parse_response
 from app import writing_flow
 pid=project(client);task=tasks.enqueue(pid,'paper_plan',{'max_plan_requests':5})
 calls=[];raw=raw_plan('section-id');good={k:raw[k] for k in ('tasks','requirements','visuals','preparations','edges')}
 def respond(*a,**k):calls.append(k['stage']);return {'text':db.dumps(good) if repair_valid else 'still invalid'}
 monkeypatch.setattr(writing_flow,'_cached_call',respond)
 if repair_valid:assert parse_response(task,'detail',{'text':'invalid'},Detail,{}, {})['tasks']
 else:expect('PLAN_RESPONSE_INVALID',lambda:parse_response(task,'detail',{'text':'invalid'},Detail,{}, {}))
 assert calls==['detail_format_repair']


def test_structural_failure_is_editable_but_never_an_execution_head(client):
 pid=project(client);manual_package(client,pid);sid=section(client,pid)
 raw=raw_plan(sid);raw['tasks'][0]['node_id']='unknown-owner'
 task=tasks.enqueue(pid,'paper_plan',{})
 draft=plans.save_incomplete(pid,raw,task,{}, {'basis':plans.basis(pid)}, {'code':'PLAN_TASK_OWNER','message':'任务归属需修订'})
 assert draft['state']=='building' and plans.head(pid) is None
 expect('PLAN_REVIEW_REQUIRED',lambda:plans.accept(pid,draft['id'],None,'never-accept-incomplete'))


def test_checked_current_text_can_seed_continuation_without_redrafting(client,monkeypatch):
 from test_paper_plans import _coverage
 pid,sid,plan,doc,manifest,report=_coverage(client,monkeypatch)
 saved=client.put(f'/api/v1/sections/{sid}/content',json={'base_revision_id':None,'document':doc})
 assert saved.status_code==200,saved.text
 # The check applies to the actual stored text, including storage normalization.
 actual=db.loads(saved.json()['document'],{})
 reviewer=tasks.enqueue(pid,'paper_plan_check',{'paper_plan_revision':plan['id'],'paper_plan_compiler':COMPILER})
 context={};manifest={};runtime.attach_context(reviewer,security.require_section(sid),context,manifest)
 runtime.review_document(reviewer,security.require_section(sid),actual,context,manifest)
 task=tasks.enqueue(pid,'write_paper',{'budget_limit':1})
 payload={'snapshot':{'sections':[security.require_section(sid)]}}
 from app.writing_agent.impact import check_manifest
 row=db.one('SELECT * FROM paper_plan_execution WHERE id=?',(manifest['paper_plan_coverage']['execution_id'],))
 assert row['state']=='checked'
 assert row['document_hash']==digest(actual)
 assert row['semantic_hash']==runtime.semantic_hash(plans.current(pid),sid)
 assert not check_manifest(pid,manifest),check_manifest(pid,manifest)
 output={'paper_sections':[]};runtime.seed_verified_current(task,output,payload)
 assert len(output['paper_sections'])==1,db.loads(task['payload'],{})
 assert output['paper_sections'][0]['reused_current_revision_id']==saved.json()['id']
 assert output['paper_sections'][0]['text']==documents.plain(doc)


def test_current_body_review_preserves_derived_source_permissions(client):
 from app.paper_plan_body import prepare
 pid,sid,plan=setup_plan(client);original=file(client,pid)
 source=db.one('SELECT * FROM sources WHERE file_id=?',(original['id'],))
 doc=documents.normalize(documents.text_document('本段保留给定原文的范围与条件。'));doc['content'][0]['attrs']['sourceIds']=[source['id']]
 saved=client.put(f'/api/v1/sections/{sid}/content',json={'base_revision_id':None,'document':doc});assert saved.status_code==200,saved.text
 db.execute("UPDATE files SET egress='local_only' WHERE id=?",(original['id'],))
 task=tasks.enqueue(pid,'paper_plan_check',{})
 with pytest.raises(HTTPException) as caught:prepare(task,security.require_section(sid),documents.current(security.require_section(sid)))
 assert caught.value.status_code in (403,409)
 assert db.rows('SELECT * FROM generation_runs WHERE task_id=?',(task['id'],))==[]
