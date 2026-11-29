"""Whole-plan invariants exercised against isolated real SQLite databases."""
from copy import deepcopy
import pytest
from fastapi import HTTPException
from test_workbench import client,project,section,manual_package,file
from app import db,documents,tasks,security
from app import paper_plans as plans,paper_plan_runtime as runtime
from app.writing_agent.common import digest
from app.writing_agent import evidence
from app.paper_plan_models import COMPILER


def raw_plan(sid):
 return {'research_question':'如何解释系统的职责划分与限制？','work_scope':'分析当前项目的静态设计，不声称运行效果。',
  'abstract_plan':{'problem':'职责如何划分？','approach':'依据项目材料分析机制','work_scope':'静态设计','result_questions':['哪些机制有依据？']},
  'nodes':[{'id':'n1','section_id':sid,'title':'系统设计','kind':'system_design','purpose':'解释模块职责及其依据','task_ids':['t1']}],
  'tasks':[{'id':'t1','node_id':'n1','question':'模块如何分工，适用于什么范围？','required_points':['解释模块职责','解释限制'],
    'acceptance':['回答分工与适用范围'],'words_min':100,'words_max':300}],
  'requirements':[],'visuals':[],'preparations':[],'edges':[]}


def setup_plan(client,raw=None,*,accept=True):
 pid=project(client);manual_package(client,pid);sid=section(client,pid)
 data=raw(sid) if raw else raw_plan(sid)
 plan=plans.create(pid,data)
 checked=plans.record_review(pid,plan['id'],{'coverage_complete':True,'findings':[],
    'bindings':[{'requirement_id':r['id'],'status':'insufficient','evidence_ids':[],'reason':'没有原文不能宣布支持'} for r in data.get('requirements',[])],
    'summary':'核对了具体任务分工和边界'})
 if accept:plans.accept(pid,plan['id'],None,'first')
 return pid,sid,plans.get(pid,plan['id'])


def expect(code,action):
 with pytest.raises(HTTPException) as caught:action()
 assert caught.value.detail['code']==code,caught.value.detail
 return caught.value


def with_req(data,**updates):
 data['requirements']=[{'id':'r1','question':'实际实现依据是什么？','source_types':['code'],**updates}]
 data['tasks'][0]['evidence_requirement_ids']=['r1']
 return data


def test_c01_directory_has_one_owner(client):
 pid,sid,plan=setup_plan(client)
 data=deepcopy(plan['content']);data['nodes'].append({**data['nodes'][0],'id':'n2','task_ids':[]})
 expect('PLAN_DUPLICATE_HEADING',lambda:plans.create(pid,data))


def test_c02_projection_edits_cannot_silently_change_plan(client):
 pid,sid,plan=setup_plan(client)
 db.execute('UPDATE sections SET goal=? WHERE id=?',('另一目标',sid))
 expect('PLAN_PROJECTION_DRIFT',lambda:plans.validate_current(pid))


def test_c03_result_task_needs_explicit_evidence_obligation(client):
 pid=project(client);sid=section(client,pid);data=raw_plan(sid);data['tasks'][0]['assertion']='result'
 expect('PLAN_EVIDENCE_REQUIRED',lambda:plans.create(pid,data))


def test_c04_type_match_does_not_grant_semantic_support(client):
 pid,sid,plan=setup_plan(client,lambda s:with_req(raw_plan(s),required=True))
 ready=runtime.readiness(pid,plan)
 assert ready['ready_tasks']==0 and ready['requirements'][0]['support']=='insufficient'


def test_c05_local_gap_does_not_block_unrelated_task(client):
 def data(s):
  value=with_req(raw_plan(s),required=True)
  value['nodes'][0]['task_ids'].append('t2')
  value['tasks'].append({**value['tasks'][0],'id':'t2','evidence_requirement_ids':[]})
  return value
 pid,sid,plan=setup_plan(client,data)
 ready=runtime.readiness(pid,plan)
 assert {r['id']:r['ready'] for r in ready['tasks']}=={'t1':False,'t2':True}


def test_c06_core_missing_cannot_be_disguised_as_limitation(client):
 pid,sid,plan=setup_plan(client,lambda s:{**raw_plan(s),'unresolved_core':['核心比较数据尚未取得']},accept=False)
 expect('PLAN_CORE_UNRESOLVED',lambda:plans.accept(pid,plan['id'],None,'first'))
 assert plans.head(pid) is None


def test_c07_navigation_cycle_is_not_execution_cycle(client):
 pid,sid,plan=setup_plan(client)
 data=deepcopy(plan['content']);data['tasks'].append({**data['tasks'][0],'id':'t2'});data['nodes'][0]['task_ids'].append('t2')
 data['edges']=[{'producer':'t1','consumer':'t2','relation':'references'},{'producer':'t2','consumer':'t1','relation':'references'}]
 assert plans.create(pid,data)
 for edge in data['edges']:edge['relation']='follows_output'
 expect('PLAN_DEPENDENCY_CYCLE',lambda:plans.create(pid,data))


def test_c08_only_selected_visual_plans_enter_writer(client):
 def data(s):
  value=raw_plan(s);value['tasks'][0]['visual_ids']=['v1']
  value['visuals']=[{'id':'v1','anchor_task_id':'t1','title':'职责示意','kind':'diagram','purpose':'解释模块关系',
    'content':['模块与连接'],'existing_plan_id':'selected','completion_checks':['节点有依据']}]
  return value
 pid,sid,plan=setup_plan(client,data)
 task={'project_id':pid,'payload':{'paper_plan_revision':plan['id'],'paper_plan_compiler':COMPILER}}
 context={'chapter_materials':{'visual_plans':[{'id':'selected','spec':{'kind':'flowchart'}},{'id':'unselected','spec':{'kind':'flowchart'}}]}}
 runtime.attach_context(task,security.require_section(sid),context,{})
 assert context['chapter_materials']['visual_plans']==[{'id':'selected','spec':{'kind':'flowchart'}}]


def test_c09_material_is_not_execution_result(client):
 pid,sid,plan=setup_plan(client)
 f=file(client,pid);source=db.one('SELECT * FROM sources WHERE file_id=?',(f['id'],))
 item=evidence.create(pid,{'kind':'material_observation','origin_type':'source','origin_id':source['id']})
 data=deepcopy(plan['content']);with_req(data,source_types=['execution'],evidence_ids=[item['id']])
 changed=plans.create(pid,data,parent=plan['id'])
 status=runtime.requirement_status(pid,changed,changed['content']['requirements'][0])
 assert not status['ready'] and any('类型' in x for x in status['issues'])


def test_c10_stable_ids_survive_reordering(client):
 pid,sid,plan=setup_plan(client)
 data=deepcopy(plan['content']);data['tasks'].append({**data['tasks'][0],'id':'new-task'});data['tasks'].reverse();data['nodes'][0]['task_ids'].insert(0,'new-task')
 changed=plans.change(pid,plan['id'],data,plan['content_hash'])
 assert next(t for t in changed['content']['tasks'] if t['id']=='t1')==plan['content']['tasks'][0]


def test_c11_atomic_group_is_never_proportionally_sliced():
 tasks_=[{'id':'a','atomic_group':'one','words_min':100,'words_max':1000},{'id':'b','atomic_group':'one','words_min':100,'words_max':1000},
         {'id':'c','atomic_group':None,'words_min':100,'words_max':300}]
 groups=runtime.task_groups({'paper_plan':{'tasks':tasks_}})
 assert [[t['id'] for t in g] for g in groups]==[['a','b'],['c']]


def test_c12_actual_request_must_contain_originals(client):
 pid,sid,plan=setup_plan(client)
 ref={'revision_id':plan['id'],'section_id':sid,'semantic_hash':runtime.semantic_hash(plan,sid),'required_evidence_ids':['missing']}
 expect('PLAN_CONTEXT_INCOMPLETE',lambda:runtime.validate_manifest(pid,{'paper_plan':ref},context={'available_sources':[{'id':'missing'}]}))


def test_c13_derivation_cannot_hide_local_only_file(client):
 pid,sid,plan=setup_plan(client)
 f=file(client,pid);lineage=plans.lineage(pid,file_ids=[f['id']])
 db.execute("UPDATE files SET egress='local_only' WHERE id=?",(f['id'],))
 expect('PLAN_SOURCE_REVOKED',lambda:plans.validate_lineage(pid,lineage,remote=True))


def test_c14_old_plan_cannot_be_reused_after_replacement(client):
 pid,sid,plan=setup_plan(client)
 changed=plans.change(pid,plan['id'],{**plan['content'],'work_scope':'解释修订后的研究范围'},plan['content_hash'])
 plans.record_review(pid,changed['id'],{'coverage_complete':True,'findings':[],'bindings':[],'summary':'核对新范围'})
 plans.accept(pid,changed['id'],plan['id'],'second')
 expect('PLAN_VERSION_CONFLICT',lambda:runtime.from_task({'project_id':pid,'payload':{'paper_plan_revision':plan['id'],'paper_plan_compiler':COMPILER}}))


def test_c15_local_hash_ignores_unrelated_task_changes(client):
 pid,sid,plan=setup_plan(client,accept=False)
 sid2=section(client,pid);data=deepcopy(plan['content']);data['nodes'].append({**data['nodes'][0],'id':'n2','section_id':sid2,'task_ids':['t2']});data['tasks'].append({**data['tasks'][0],'id':'t2','node_id':'n2'})
 candidate=plans.create(pid,data)
 before=runtime.semantic_hash(candidate,sid)
 candidate['content']['tasks'][1]['question']='不相关章节的新问题'
 assert runtime.semantic_hash(candidate,sid)==before


def test_c16_parallel_accept_uses_expected_head(client):
 pid,sid,plan=setup_plan(client)
 expect('PLAN_VERSION_CONFLICT',lambda:plans.accept(pid,plan['id'],'wrong-head','second'))


def test_c17_idempotent_accept_preserves_generation(client):
 pid,sid,plan=setup_plan(client)
 result=plans.accept(pid,plan['id'],None,'first')
 assert result['idempotent_replay'] is True and plans.head(pid)['generation']==1


def test_c18_plan_accept_does_not_create_body_or_verification(client):
 pid,sid,plan=setup_plan(client)
 assert security.require_section(sid)['current_revision_id'] is None
 assert db.rows('SELECT * FROM paper_plan_execution WHERE project_id=?',(pid,))==[]


def test_c19_claimed_task_ids_without_actual_nodes_fail_coverage(client,monkeypatch):
 pid,sid,plan=setup_plan(client)
 task=tasks.enqueue(pid,'write',{'section_id':sid})
 context={};manifest={};runtime.attach_context(task,security.require_section(sid),context,manifest)
 from app import writing_flow
 monkeypatch.setattr(writing_flow,'_cached_call',lambda *a,**k:{'text':db.dumps({'coverage_complete':True,'items':[{'task_id':'t1','status':'covered','node_ids':[],'reason':'声称完成'}],'summary':'声称覆盖'})})
 doc=documents.normalize(documents.text_document('模块具有不同职责，需要保留适用范围。'))
 expect('PLAN_COVERAGE_INVALID',lambda:runtime.review_document(task,security.require_section(sid),doc,context,manifest))


def test_c20_lock_conflicts_cannot_be_solved_by_new_plan(client):
 pid,sid,plan=setup_plan(client)
 response=client.put(f'/api/v1/sections/{sid}/content',json={'base_revision_id':None,'document':documents.text_document('人工结论')})
 assert response.status_code==200
 revision=response.json();node=db.loads(revision['document'])['content'][0]['attrs']['nodeId']
 assert client.put(f'/api/v1/sections/{sid}/locks',json={'node_ids':[node]}).status_code==200
 doc=db.loads(revision['document']);doc['content'][0]['content'][0]['text']='模型替换'
 assert client.put(f'/api/v1/sections/{sid}/content',json={'base_revision_id':revision['id'],'document':doc}).status_code==409


def test_c21_formal_export_requires_actual_current_body(client):
 pid,sid,plan=setup_plan(client)
 expect('PLAN_EXPORT_BLOCKED',lambda:runtime.export_status(pid,{'sections':[security.require_section(sid)],'revisions':{}},strict=True))


def test_c22_independent_regeneration_excludes_draft_lineage(client):
 pid,sid,plan=setup_plan(client)
 f=file(client,pid,role='draft');lineage=plans.lineage(pid,file_ids=[f['id']])
 expect('PLAN_DRAFT_LINEAGE',lambda:plans.create(pid,plan['content'],mode='independent',source_lineage=lineage))


@pytest.mark.parametrize('kind',['write','write_paper','agent_step'])
def test_c23_all_writing_entrypoints_bind_the_same_plan(client,kind):
 pid,sid,plan=setup_plan(client)
 result=runtime.bind_payload(pid,kind,{'section_id':sid})
 assert result['paper_plan_revision']==plan['id'] and result['paper_plan_compiler']==COMPILER


def test_c24_planning_has_bounded_requests(client):
 from app.paper_plan_generation import call
 pid=project(client);task=tasks.enqueue(pid,'paper_plan',{'max_plan_requests':0})
 expect('PLAN_REQUEST_LIMIT',lambda:call(task,'example',{},{}))


def test_c25_rule_version_change_invalidates_plan(client):
 pid,sid,plan=setup_plan(client)
 db.execute('UPDATE projects SET rule_package_id=NULL WHERE id=?',(pid,))
 expect('PLAN_PROJECTION_DRIFT',lambda:plans.validate_current(pid))


def test_c26_parent_budget_counts_only_owned_tasks(client):
 pid,sid,plan=setup_plan(client)
 assert security.require_section(sid)['target_words']==200


@pytest.mark.parametrize('edit',['foreign_section','unknown_task','duplicate_task','unknown_requirement','extra_state'])
def test_c27_invalid_or_untrusted_plan_data_rejected(client,edit):
 pid,sid,plan=setup_plan(client);data=deepcopy(plan['content'])
 if edit=='foreign_section':data['nodes'][0]['section_id']='somebody-elses-section'
 elif edit=='unknown_task':data['nodes'][0]['task_ids']=['unknown']
 elif edit=='duplicate_task':data['tasks'].append(deepcopy(data['tasks'][0]))
 elif edit=='unknown_requirement':data['tasks'][0]['evidence_requirement_ids']=['unknown']
 else:data['tasks'][0]['verified']=True
 with pytest.raises(HTTPException):plans.create(pid,data)


def test_c28_merged_document_cannot_inherit_unrelated_report(client):
 pid,sid,plan=setup_plan(client)
 ref={'revision_id':plan['id'],'section_id':sid,'semantic_hash':runtime.semantic_hash(plan,sid)}
 expect('PLAN_COVERAGE_STALE',lambda:runtime.validate_coverage(pid,documents.text_document('合并后正文'),{'paper_plan':ref}))


def test_c29_missing_required_asset_blocks_formal_export(client):
 def data(s):
  raw=raw_plan(s);raw['tasks'][0]['visual_ids']=['v1'];raw['visuals']=[{'id':'v1','anchor_task_id':'t1','title':'结构图','kind':'diagram','purpose':'说明结构','content':['节点关系'],'completion_checks':['可读']}];return raw
 pid,sid,plan=setup_plan(client,data)
 report=runtime.export_status(pid,{'sections':[],'revisions':{}})
 assert any(f['code']=='PLAN_VISUAL_UNCHECKED' for f in report['findings'])


def test_c30_contradiction_never_counts_as_ready(client):
 pid,sid,plan=setup_plan(client,lambda s:with_req(raw_plan(s)))
 value=deepcopy(plan);value['validation']['semantic']['bindings'][0]['status']='contradicts'
 assert runtime.readiness(pid,value)['ready_tasks']==0


def test_c31_grouping_is_deterministic():
 data={'paper_plan':{'tasks':[{'id':str(i),'atomic_group':None,'words_min':100,'words_max':450} for i in range(12)]}}
 assert runtime.task_groups(data)==runtime.task_groups(deepcopy(data))
 assert sum(len(g) for g in runtime.task_groups(data))==12


def test_c32_progress_keeps_plan_and_body_separate(client):
 pid,sid,plan=setup_plan(client)
 response=client.get(f'/api/v1/projects/{pid}/paper-plans')
 assert response.status_code==200,response.text
 data=response.json();assert data['current']['state']=='accepted' and data['readiness']['planned_tasks']==1
 assert data['tasks']==[] and db.rows('SELECT * FROM revisions')==[]


def test_c33_partial_plan_cannot_omit_existing_section(client):
 pid,sid,plan=setup_plan(client,accept=False);section(client,pid)
 expect('PLAN_OUTLINE_INCOMPLETE',lambda:plans.create(pid,plan['content']))


def test_c34_preparation_does_not_execute_experiment(client,monkeypatch):
 from app.paper_plan_preparation import process
 def data(s):
  raw=raw_plan(s);raw['preparations']=[{'id':'m1','kind':'experiment','title':'采集真实记录','method':'在实际应用运行场景','output':'执行记录','completion_checks':['环境与结果完整']}];return raw
 pid,sid,plan=setup_plan(client,data)
 task=tasks.enqueue(pid,'paper_plan_prepare',{'plan_revision':plan['id']})
 response=process(task)
 assert response['changed'] is False and response['preparations'][0]['state']=='todo'
 assert db.rows('SELECT * FROM generation_runs')==[]


def test_c35_accept_failure_rolls_back_all_projections(client,monkeypatch):
 pid,sid,plan=setup_plan(client,accept=False)
 before=security.require_section(sid);original=db.execute
 def broken(sql,args=()):
  if sql.startswith('UPDATE writing_project_state'):raise RuntimeError('injected failure')
  return original(sql,args)
 monkeypatch.setattr(db,'execute',broken)
 with pytest.raises(RuntimeError):plans.accept(pid,plan['id'],None,'broken')
 assert plans.head(pid) is None
 assert security.require_section(sid)==before
 assert db.rows('SELECT * FROM section_contract_versions')==[]


def test_c36_stage_recovery_uses_saved_input_not_new_model_call(client,monkeypatch):
 from app.paper_plan_generation import call
 pid=project(client);task=tasks.enqueue(pid,'paper_plan',{})
 key=digest(['stage',0,{'x':1},{}])
 db.execute('UPDATE tasks SET result=? WHERE id=?',(db.dumps({'plan_stages':{'stage:0':{'input_hash':key,'response':{'text':'saved'}}}}),task['id']))
 assert call(task,'stage',{'x':1},{})=={'text':'saved'}
 expect('PLAN_VERSION_CONFLICT',lambda:call(task,'stage',{'x':2},{}))


def test_c37_accept_does_not_invalidate_its_own_projection(client):
 pid,sid,plan=setup_plan(client)
 assert plans.validate_current(pid)['id']==plan['id']
 assert plan['basis']['outline_revision']!=plan['adopted_output']['scope']['outline_revision']


def test_c38_scope_mismatch_not_satisfied_by_real_observation(client):
 pid,sid,plan=setup_plan(client);f=file(client,pid)
 source=db.one('SELECT * FROM sources WHERE file_id=?',(f['id'],))
 item=evidence.create(pid,{'kind':'material_observation','origin_type':'source','origin_id':source['id']})
 req={'id':'r','question':'适用版本','source_types':['material'],'evidence_ids':[item['id']],'expected_scope':{'snapshot_id':'new-version'}}
 result=runtime.requirement_status(pid,plan,req)
 assert not result['ready'] and any('不匹配' in x for x in result['issues'])


def _coverage(client,monkeypatch):
 pid,sid,plan=setup_plan(client);task=tasks.enqueue(pid,'write',{'section_id':sid})
 context={};manifest={};runtime.attach_context(task,security.require_section(sid),context,manifest)
 doc=documents.normalize(documents.text_document('说明模块职责和适用范围。'));nid=doc['content'][0]['attrs']['nodeId']
 from app import writing_flow
 monkeypatch.setattr(writing_flow,'_cached_call',lambda *a,**k:{'text':db.dumps({'coverage_complete':True,'items':[{'task_id':'t1','status':'covered','node_ids':[nid],'reason':'说明了职责与范围'}],'summary':'核对当前实际正文'})})
 result=runtime.review_document(task,security.require_section(sid),doc,context,manifest)
 return pid,sid,plan,doc,manifest,result


def test_c39_manual_edit_invalidates_previous_coverage(client,monkeypatch):
 pid,sid,plan,doc,manifest,result=_coverage(client,monkeypatch)
 runtime.validate_coverage(pid,doc,manifest)
 doc['content'][0]['content'][0]['text']='删除了关键解释。'
 expect('PLAN_COVERAGE_STALE',lambda:runtime.validate_coverage(pid,doc,manifest))


def test_c40_coverage_has_exact_node_text_identity(client,monkeypatch):
 pid,sid,plan,doc,manifest,result=_coverage(client,monkeypatch)
 span=result['items'][0]['spans'][0]
 assert span['node_id']==doc['content'][0]['attrs']['nodeId']
 assert span['text_hash']==digest(documents.plain(doc['content'][0]))
 assert span['end_cp']==len(documents.plain(doc['content'][0]))
