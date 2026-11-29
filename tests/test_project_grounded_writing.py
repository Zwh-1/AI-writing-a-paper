"""Project-specific reading, composite rule scope and pre-draft understanding."""
from copy import deepcopy
from datetime import datetime, timedelta
import time
import json

import pytest
from fastapi import HTTPException
from test_workbench import client, project, manual_package  # noqa: F401
from test_writing_agent import env  # noqa: F401
from app import db, rules, tasks, provider, security, writing_live, writing_flow, paper_writing
from app import project_grounding as grounding, project_understanding as understanding, writing_rule_use
from app.writing_agent import repository
from app.writing_agent.common import state,update_state


def add_rule(c,pid,scope,text,conditions=None):
    response=c.post(f'/api/v1/projects/{pid}/rules',json={'scope':scope,'statement':text,
        'conditions':conditions or {},'modality':'mandatory'})
    assert response.status_code==200,response.text
    return response.json()['id']


def test_composite_chapter_loads_both_parts_and_preserves_each_rules_scope(client):
    pid=project(client)
    technical=add_rule(client,pid,'methodology','只介绍当前系统实际使用的技术。',
                       {'field':'section_kind','op':'eq','value':'methodology','scope_note':'只约束相关技术介绍部分'})
    review=add_rule(client,pid,'literature_review','比较已读取的代表研究。')
    design=add_rule(client,pid,'system_design','解释模块设计。')
    package=rules.publish(pid);frozen=db.one('SELECT * FROM rule_packages WHERE id=?',(package['id'],))
    before=deepcopy(frozen)
    selected=rules.applicable(frozen,{'id':'mixed','title':'第二章 相关技术与研究现状','kind':'literature'},'generate')
    assert {r['id'] for r in selected}=={technical,review}
    spec=writing_rule_use.for_context(selected)
    assert next(r for r in spec if r['id']==technical)['applies_to']==[{'kind':'methodology','target':'本章“相关技术”部分'}]
    assert next(r for r in spec if r['id']==technical)['conditions']['scope_note']=='只约束相关技术介绍部分'
    only_review=rules.applicable(frozen,{'id':'pure','title':'文献综述','kind':'literature'},'generate')
    assert {r['id'] for r in only_review}=={review}
    assert db.one('SELECT * FROM rule_packages WHERE id=?',(package['id'],))==before


def test_title_parts_do_not_override_operation_or_language_conditions(client):
    pid=project(client)
    rid=add_rule(client,pid,'methodology','英文相关技术要求。',{'field':'language','op':'eq','value':'en'})
    pack=rules.publish(pid);package=db.one('SELECT * FROM rule_packages WHERE id=?',(pack['id'],))
    assert not rules.applicable(package,{'id':'s','title':'相关技术与研究现状','kind':'literature'},'generate')


def seed_project(env):
    files={'README.md':'# Campus Record\n学生提交记录，审核者审批后保存。\n',
           'backend/routes/records.ts':'import { approve } from "../services/records";\nexport function route(){ return approve(); }\n',
           'backend/services/records.ts':'export function approve(){ return "approved"; }\n',
           'backend/models/record.ts':'export const status = ["pending", "approved"];\n',
           'backend/security/guard.ts':'export function mayApprove(role: string){ return role === "reviewer"; }\n',
           'backend/tests/record.test.ts':'export function testApproval(){ return "test definition only"; }\n',
           'vendor/services/unrelated.ts':'export function misleading(){ return "not our workflow"; }\n',
           'package.json':'{"name":"campus-record","scripts":{"start":"node backend/main.js"}}'}
    for name,text in files.items():
        path=env['root']/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text(text,encoding='utf-8')
    snapshot=repository.capture(env['pid'],env['binding']['id'])
    return snapshot


def test_source_classification_does_not_confuse_archives_tests_or_module_configs_with_business_code():
    assert grounding.categories('docs/archive/DATABASE-MIGRATION.md')==[]
    assert grounding.categories('backend/tests/auth-service.test.ts')==['tests']
    assert 'business' not in grounding.categories('circuits/scripts/modules.config.js')
    assert 'business' in grounding.categories('backend/src/domains/records/service.ts')
    assert grounding.DEPENDENCY.search('logs/verify-auth-hardening.mjs')
    assert grounding._rank('backend/src/security/verify.ts','')<grounding._rank('scripts/auth.ts','')


def test_project_reading_spans_business_data_and_permissions_without_claiming_full_read(env):
    snapshot=seed_project(env)
    dossier,items=grounding.collect(env['pid'],snapshot['id'],{'kind':'implementation'},'records')
    paths={r['path'] for r in dossier['readings']}
    assert {'README.md','backend/routes/records.ts','backend/services/records.ts',
            'backend/models/record.ts','backend/security/guard.ts'}<=paths
    assert all(not path.startswith('vendor/') for path in paths)
    assert not any(path.endswith('AGENTS.md') or path.endswith('.env') for path in paths)
    assert dossier['coverage']['complete_repository_read'] is False
    assert all(row['support']=='not_assessed' for row in dossier['questions'])
    assert any(item['kind']=='test_definition' for item in items)
    assert not any(item['kind'] in {'test_run','deployment'} for item in items)
    again,other=grounding.collect(env['pid'],snapshot['id'],{'kind':'implementation'},'records',items)
    assert {r['id'] for r in other}=={r['id'] for r in items}


@pytest.mark.parametrize(('kind','expected'),[
    ('introduction',{'overview','business'}),
    ('literature',{'overview'}),
    ('conclusion',{'overview'}),
    ('abstract',{'overview'}),
])
def test_nontechnical_chapters_use_only_their_project_reading_scope(env,kind,expected):
    snapshot=seed_project(env)
    dossier,_=grounding.collect(env['pid'],snapshot['id'],{'kind':kind},'records')
    supplied={row['id'] for row in dossier['questions'] if row['evidence_ids']}
    assert supplied==expected


def test_existing_code_does_not_suppress_current_chapter_project_reading(env):
    snapshot=seed_project(env)
    update_state(env['pid'],state(env['pid'])['revision'],target_snapshot_id=snapshot['id'])
    section=security.require_section(env['sid'])
    payload,manifest,items=writing_live.prepare(env['pid'],section,'records')
    assert payload['project_grounding']['snapshot_id']==snapshot['id']
    required=set(payload['project_grounding']['required_evidence_ids'])
    assert required and required.isdisjoint(payload['automatic_project_evidence_ids'])
    assert required<={row['id'] for row in items}
    assert manifest['project_grounding_hash']==payload['project_grounding']['hash']
    assert any(row['payload'].get('path')=='backend/services/records.ts' for row in items)


def test_project_reading_rechecks_egress_and_packed_navigation_never_claims_missing_evidence(env):
    dossier,items=grounding.collect(env['pid'],env['snapshot']['id'],{'kind':'body'},'allowed')
    hidden=grounding.available(dossier,[])
    assert hidden['readings']==[] and all(not q['evidence_ids'] for q in hidden['questions'])
    repository.set_egress(env['pid'],env['binding']['id'],'local_only')
    with pytest.raises(HTTPException):grounding.collect(env['pid'],env['snapshot']['id'],{'kind':'body'},'allowed')


def synthetic_understanding(dossier,evidence):
    ids=[row['id'] for row in evidence]
    return {'observations':[{'question_id':q['id'],'status':'partial' if q['evidence_ids'] else 'unknown',
             'summary':'只描述给定范围。','evidence_ids':q['evidence_ids'],'limitations':['没有执行记录。']}
             for q in dossier['questions']],
            'workflows':[{'name':'权限判断','steps':[{'description':'检查两项合取条件。','evidence_ids':ids[:1]}]}],
            'identity_gaps':[]}


@pytest.mark.parametrize('mutation',['unknown_evidence','missing_question','unbound_step'])
def test_understanding_rejects_unread_or_unaccounted_claims(env,mutation):
    dossier,items=grounding.collect(env['pid'],env['snapshot']['id'],{'kind':'body'},'allowed')
    response=synthetic_understanding(dossier,items)
    if mutation=='unknown_evidence':response['observations'][0]['evidence_ids']=['invented']
    elif mutation=='missing_question':response['observations'].pop()
    else:response['workflows'][0]['steps'][0]['evidence_ids']=[]
    with pytest.raises(ValueError):understanding.parse(db.dumps(response),dossier,items)


def test_understanding_bundles_only_frozen_chapter_versions(env):
    dossier,items=grounding.collect(env['pid'],env['snapshot']['id'],{'kind':'body'},'allowed')
    catalogue=[{'section_id':'other-section','revision_id':'revision-1'}]
    response=synthetic_understanding(dossier,items)
    request={'section_id':'other-section','revision_id':'revision-1','reason':'核对章节分工'}
    response['chapter_read_requests']=[request]
    parsed=understanding.parse(db.dumps(response),dossier,items,catalogue)
    assert parsed['chapter_read_requests']==[request]
    response['chapter_read_requests'][0]['revision_id']='stale-revision'
    with pytest.raises(ValueError,match='冻结目录或版本'):
        understanding.parse(db.dumps(response),dossier,items,catalogue)


def test_rule_loading_is_not_treated_as_compliance_and_unlocated_pass_is_unknown():
    ruleset=[{'id':'r','statement':'解释适用条件。'}];paragraphs=[{'text':'原文。'}]
    reviews,findings,complete=writing_rule_use.parse_reviews({},ruleset,paragraphs)
    assert not complete
    reviews,findings,complete=writing_rule_use.parse_reviews({'rule_reviews':[
        {'rule_id':'r','status':'satisfied','paragraph_indices':[0],'quote':'并不存在的原句','reason':'已加载'}]},ruleset,paragraphs)
    assert not complete and reviews[0]['status']=='unknown'


def test_rule_violation_is_located_and_enters_revision_findings():
    reviews,findings,complete=writing_rule_use.parse_reviews({'rule_reviews':[
        {'rule_id':'r','status':'violation','paragraph_indices':[0],'quote':'原文。','reason':'没有解释条件。'}]},
        [{'id':'r'}],[{'text':'原文。'}])
    assert complete and findings[0]['kind']=='rule_application' and findings[0]['rule_id']=='r'


def test_mandatory_rule_violation_uses_the_paragraph_containing_its_actual_quote():
    _,findings,complete=writing_rule_use.parse_reviews({'rule_reviews':[
        {'rule_id':'r','status':'violation','paragraph_indices':[0,1],'quote':'真正的问题。','reason':'条件被删。'}]},
        [{'id':'r','modality':'mandatory'}],[{'text':'正确原文。'},{'text':'真正的问题。'}])
    assert complete and findings[0]['paragraph_index']==1 and findings[0]['severity']=='blocker'


def test_design_cannot_substitute_generic_prose_for_supplied_project_sources():
    context={'project_grounding':{'snapshot_id':'s'},'project_evidence':[{'id':'code','origin_type':'code'}]}
    candidate=[{'text':'分层架构有助于提高系统质量。'}]
    assert writing_flow._project_anchor_findings({'kind':'system_design'},candidate,context)[0]['kind']=='project_grounding_missing'
    linked=[{'text':'本项目采用明确的权限流程。','claim_spans':[{'evidence_ids':['code']}]}]
    assert not writing_flow._project_anchor_findings({'kind':'system_design'},linked,context)
    assert not writing_flow._project_anchor_findings({'kind':'literature'},candidate,context)


def test_rule_review_batches_cover_every_applicable_rule_without_truncation(env,monkeypatch):
    from test_writing_flow_safety import _running
    task=_running(env);seen=[]
    applications=[{'id':'r'+str(index),'modality':'mandatory'} for index in range(25)]
    paragraphs=[{'text':'本段仅解释给定项目的合取授权条件。'}]
    def transport(system,user,images=None):
        payload=db.loads(user);seen.append(payload)
        return reply({'coverage_complete':True,'findings':[],'rule_reviews':[
            {'rule_id':row['id'],'status':'satisfied','paragraph_indices':[0],
             'quote':paragraphs[0]['text'],'reason':'合成规则的适用条件保留。'} for row in payload['rule_applications']]})
    monkeypatch.setattr(provider,'generate',transport)
    review=writing_flow._discourse(task,{'id':env['sid']},paragraphs,{'rules':'合成条款正文','rule_applications':applications},{})
    assert [len(row['rule_applications']) for row in seen]==[25]
    assert all('rules' not in row for row in seen)
    assert [row['review_paragraph_organization'] for row in seen]==[True]
    assert review['coverage_complete'] and review['rule_coverage_complete']
    assert {row['rule_id'] for row in review['rule_reviews']}=={row['id'] for row in applications}


def test_rule_review_reuses_compact_candidate_context_after_first_batch(env,monkeypatch):
    from test_writing_flow_safety import _running
    task=_running(env);seen=[]
    applications=[{'id':'r'+str(index),'modality':'mandatory','statement':'保留规则'+str(index)} for index in range(70)]
    paragraphs=[{'text':'本段仅解释给定项目的合取授权条件。'}]
    def transport(system,user,images=None):
        payload=db.loads(user);seen.append(payload)
        return reply({'coverage_complete':True,'findings':[],'rule_reviews':[
            {'rule_id':row['id'],'status':'satisfied','paragraph_indices':[0],
             'quote':paragraphs[0]['text'],'reason':'合成规则的适用条件保留。'} for row in payload['rule_applications']]})
    monkeypatch.setattr(provider,'generate',transport)
    review=writing_flow._discourse(task,{'id':env['sid']},paragraphs,
        {'rules':'不应重复发送的完整规则包','rule_applications':applications,
         'paper_draft_sections':[{'text':'过往章节'*100}]},{})
    seen.sort(key=lambda row:row['rule_review_batch']['index'])
    assert [len(row['rule_applications']) for row in seen]==[32,32,6]
    assert all('rules' not in row for row in seen)
    assert 'paper_draft_sections' in seen[0]
    assert all('paper_draft_sections' not in row for row in seen[1:])
    assert review['rule_coverage_complete'] and len(review['rule_reviews'])==70


def test_full_paper_snapshot_ignores_unrelated_live_and_unused_record_changes(env,monkeypatch):
    snapshot=paper_writing.frozen_state(env['pid'])
    original_versions=writing_live.versions(env['pid'])
    changed_versions={**original_versions,'material_revision':original_versions['material_revision']+1,
                      'bibliography_revision':original_versions['bibliography_revision']+1}
    monkeypatch.setattr(writing_live,'versions',lambda *args,**kwargs:changed_versions)
    task={'id':'scope-test-task','project_id':env['pid'],
          'payload':db.dumps({'snapshot':snapshot,'snapshot_hash':writing_flow.digest(snapshot)})}
    paper_writing.validate_snapshot(task)


def test_scoped_live_versions_still_reject_changes_to_a_supplied_file():
    baseline={'writing_state':{'core_version_id':'core','target_snapshot_id':None,'contract_heads_json':'{}'},
              'files':[{'id':'used','sha256':'a','egress':'selected_content'},
                       {'id':'unused','sha256':'x','egress':'selected_content'}],
              'knowledge_heads':[],'selections':[],'artifacts':[],
              'format':{},'template':None,'figure_policy':{}}
    manifest={'section_id':'section','file_ids':['used'],'project_snapshot_used':False}
    changed_unused={**baseline,'files':[baseline['files'][0],{'id':'unused','sha256':'y','egress':'selected_content'}]}
    changed_used={**baseline,'files':[{'id':'used','sha256':'b','egress':'selected_content'},baseline['files'][1]]}
    assert writing_live.scoped_versions(baseline,manifest)==writing_live.scoped_versions(changed_unused,manifest)
    assert writing_live.scoped_versions(baseline,manifest)!=writing_live.scoped_versions(changed_used,manifest)


@pytest.mark.parametrize('directed_read',[False,True])
@pytest.mark.parametrize('force_fresh',[False,True])
def test_real_writer_understands_code_before_draft_and_audits_rules(env,monkeypatch,directed_read,force_fresh):
    db.set_setting('provider',{**provider.config(),'context_limit':128000})
    calls=[]
    def transport(system,user,images=None):
        payload=db.loads(user);calls.append(payload)
        if payload.get('operation')=='understand_project':
            dossier={'questions':[{'id':q['id'],'evidence_ids':q['evidence_ids']} for q in payload['question_map']]}
            result=synthetic_understanding(dossier,payload['project_evidence'])
            if directed_read and sum(p.get('operation')=='understand_project' for p in calls)==1:
                result['read_requests']=[{'question_id':'permissions','path':'gate.ts','line_start':1,'line_end':2}]
            return reply(result)
        if payload.get('operation')=='review_candidate_discourse':
            text=payload['candidate_paragraphs'][0]['text']
            return reply({'coverage_complete':True,'findings':[],'rule_reviews':[
                {'rule_id':r['id'],'status':'satisfied','paragraph_indices':[0],'quote':text,
                 'reason':'保留合取条件及静态代码边界。'} for r in payload['rule_applications']]})
        if payload.get('operation')=='verify_claim_batch':
            return reply({'claim_reviews':[{'claim_id':r['claim_id'],'support':'supported',
                'source_quotes':[{'source_id':payload['actual_sources'][0]['id'],'quote':payload['actual_sources'][0]['text']}]} for r in payload['claims']],
                'point_reviews':[{'point_id':p['id'],'status':'complete','paragraph_indices':[0],
                                 'evidence_text':payload['candidate_paragraphs'][0]['text']} for p in payload['task_points']],
                'findings':[]})
        assert payload.get('project_understanding') and payload['rule_applications']
        code=next(row for row in payload['project_evidence'] if row.get('origin_type')=='code')
        text='只有发行方且开关启用时操作才被允许，此处仅描述静态代码条件。'
        return reply({'paragraphs':[{'text':text,'evidence_ids':[code['id']],
            'brief_points':[p['id'] for p in payload['writing_brief']['points']],
            'claim_spans':[{'local_id':'c','text':text,'evidence_ids':[code['id']]}]}]})
    monkeypatch.setattr(provider,'generate',transport)
    task=tasks.enqueue(env['pid'],'write',{'section_id':env['sid'],'base_revision_id':None,'operation':'generate','force_project_understanding':force_fresh})
    assert tasks.run_one()
    stored=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    assert stored['status']=='succeeded',stored['error']
    result=db.loads(stored['result'])
    assert calls[0]['operation']=='understand_project'
    assert result['writing_quality']['discourse']['rule_coverage_complete']
    assert result['manifest']['project_understanding_hash']
    assert sum(p.get('operation')=='understand_project' for p in calls)==(2 if directed_read else 1)
    assert len(result['writing_quality']['project_understanding']['run_ids'])==(2 if directed_read else 1)


def test_failed_project_understanding_stops_before_generic_drafting(env,monkeypatch):
    db.set_setting('provider',{**provider.config(),'context_limit':128000})
    calls=[]
    def transport(system,user,images=None):
        payload=db.loads(user);calls.append(payload)
        assert payload['operation']=='understand_project'
        return reply({'paragraphs':[{'text':'通用模板不能代替项目理解。'}]})
    monkeypatch.setattr(provider,'generate',transport)
    task=tasks.enqueue(env['pid'],'write',{'section_id':env['sid'],'base_revision_id':None,'operation':'generate'})
    assert tasks.run_one()
    result=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    assert result['status']=='failed' and '项目理解' in result['error']
    assert len(calls)==understanding.FORMAT_ATTEMPTS


def test_repeated_writing_reuses_persistent_project_understanding(env,monkeypatch):
    from test_writing_continuity import chapter
    chapter(env['client'],env['pid'],'背景','已保存的研究背景，供章节衔接。')
    flow=writing_flow.settings(env['pid']);flow['context_mode']='hierarchical_v1'
    db.set_setting('writing_flow:'+env['pid'],flow)
    db.set_setting('provider',{**provider.config(),'context_limit':64000})
    calls=[]
    def transport(system,user,images=None):
        payload=db.loads(user);calls.append(payload)
        if payload.get('operation')=='understand_project':
            dossier={'questions':[{'id':q['id'],'evidence_ids':q['evidence_ids']} for q in payload['question_map']]}
            return reply(synthetic_understanding(dossier,payload['project_evidence']))
        if payload.get('operation')=='review_candidate_discourse':
            text=payload['candidate_paragraphs'][0]['text']
            return reply({'coverage_complete':True,'findings':[],'rule_reviews':[
                {'rule_id':r['id'],'status':'satisfied','paragraph_indices':[0],'quote':text,
                 'reason':'保留当前快照中的实际条件。'} for r in payload['rule_applications']]})
        if payload.get('operation')=='verify_claim_batch':
            return reply({'claim_reviews':[{'claim_id':r['claim_id'],'support':'supported',
                'source_quotes':[{'source_id':payload['actual_sources'][0]['id'],'quote':payload['actual_sources'][0]['text']}]} for r in payload['claims']],
                'point_reviews':[{'point_id':p['id'],'status':'complete','paragraph_indices':[0],
                                 'evidence_text':payload['candidate_paragraphs'][0]['text']} for p in payload['task_points']],
                'findings':[]})
        code=next(row for row in payload['project_evidence'] if row.get('origin_type')=='code')
        text='只有发行方且开关启用时操作才被允许，此处仅描述静态代码条件。'
        return reply({'paragraphs':[{'text':text,'evidence_ids':[code['id']],
            'brief_points':[p['id'] for p in payload['writing_brief']['points']],
            'claim_spans':[{'local_id':'c','text':text,'evidence_ids':[code['id']]}]}]})
    monkeypatch.setattr(provider,'generate',transport)
    results=[]
    for _ in range(2):
        if results:
            # A complete legacy-style cache hit must also populate the new shared cards.
            db.execute('DELETE FROM project_fact_cards WHERE project_id=?',(env['pid'],))
        task=tasks.enqueue(env['pid'],'write',{'section_id':env['sid'],'base_revision_id':None,'operation':'generate'})
        assert tasks.run_one()
        result=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
        assert result['status']=='succeeded',result['error']
        results.append(db.loads(result['result']))
    assert sum(payload.get('operation')=='understand_project' for payload in calls)==1
    cache=db.one('SELECT packet_json FROM project_understanding_cache WHERE project_id=?',(env['pid'],))
    assert cache and db.loads(cache['packet_json'])['status']=='complete'
    assert db.loads(cache['packet_json'])['chapter_read_requests']==[]
    assert results[1]['manifest']['project_understanding_cache_hit'] is True
    assert db.one('SELECT COUNT(*) n FROM project_fact_cards WHERE project_id=?',(env['pid'],))['n']>0
    from app import project_map
    view=project_map.snapshot_view(env['pid'],env['snapshot']['id'])
    assert any(feature['kind']=='workflow' and feature['name']=='权限判断' for feature in view['features'])


def test_preparation_timeout_is_persisted_and_blocks_another_model_request(env,monkeypatch):
    task=tasks.enqueue(env['pid'],'write_paper',{'generation_order':[env['sid']]})
    row=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    started=paper_writing.begin_preparation(row,env['sid'])['started_at']
    deadline=datetime.fromisoformat(started)+timedelta(seconds=paper_writing.PREPARATION_LIMIT_SECONDS+1)
    monkeypatch.setattr(db,'now',lambda:deadline.isoformat())
    monkeypatch.setattr(provider,'generate',lambda *args,**kwargs:pytest.fail('request must not start after preparation timeout'))

    with pytest.raises(HTTPException) as error:
        tasks.model_call(row,'system','{}',{})

    assert error.value.status_code==408
    saved=db.loads(db.one('SELECT result FROM tasks WHERE id=?',(task['id'],))['result'])
    assert saved['preparation']['status']=='timed_out'
    assert saved['preparation']['elapsed_seconds']>=paper_writing.PREPARATION_LIMIT_SECONDS
    assert not db.rows('SELECT id FROM generation_runs WHERE task_id=?',(task['id'],))


def test_preparation_model_request_timeout_uses_remaining_window(env,monkeypatch):
    task=tasks.enqueue(env['pid'],'write_paper',{'generation_order':[env['sid']]})
    row=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    started=paper_writing.begin_preparation(row,env['sid'])['started_at']
    before_deadline=datetime.fromisoformat(started)+timedelta(
        seconds=paper_writing.PREPARATION_LIMIT_SECONDS-12)
    monkeypatch.setattr(db,'now',lambda:before_deadline.isoformat())

    cap=paper_writing.preparation_timeout_cap(row)
    with provider.timeout_cap(cap):
        assert provider.config()['timeout_seconds']<=cap
    assert 0<cap<=12


def test_provider_attempt_does_not_start_after_its_timeout_deadline(monkeypatch):
    clock=[100.]
    monkeypatch.setattr(provider.time,'monotonic',lambda:clock[0])
    with provider.attempt_budget(1) as budget:
        with provider.timeout_cap(.001):
            clock[0]+=.01
            with pytest.raises(provider.ProviderError,match='时限已到'):
                with provider._model_attempt():pass
        assert budget['used']==0


def test_whole_paper_preparation_clock_starts_before_initial_validation(env,monkeypatch):
    task=tasks.enqueue(env['pid'],'write_paper',{'generation_order':[env['sid']]})
    row=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))

    def stop_after_clock(current):
        assert paper_writing._load_task_output(current)['preparation']['status']=='preparing'
        raise RuntimeError('validation probe')

    monkeypatch.setattr(paper_writing,'validate_request',stop_after_clock)
    with pytest.raises(RuntimeError,match='validation probe'):
        paper_writing.run(row)

    assert paper_writing._load_task_output(row)['preparation']['started_at']


def test_understanding_resume_rejects_supplemental_evidence_permission_changes(env,monkeypatch):
    from app.writing_agent import evidence as evidence_module

    task=tasks.enqueue(env['pid'],'write_paper',{'generation_order':[env['sid']]})
    task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    original={'snapshot_id':'snapshot','readings':[],'chapter_materials':{}}
    restored={'snapshot_id':'snapshot','hash':'restored-hash',
              'readings':[{'evidence_id':'supplemental'}],'chapter_materials':{}}
    packet={'version':understanding.CHECKPOINT_VERSION,'section_id':env['sid'],'base_key':'same-input',
            'snapshot_id':'snapshot','status':'complete','grounding':restored,
            'next_iteration':understanding.MAX_READ_ROUNDS+1,
            'supplemental_evidence_ids':['supplemental'],
            'supplemental_evidence_stamps':{'supplemental':{
                'origin_version':'file-v1','permission_stamp':'permission-v1'}},
            'run_ids':['run'],'understanding':{'hash':'understanding-hash'}}
    db.execute('UPDATE tasks SET result=? WHERE id=?',
               (db.dumps({'project_understanding_checkpoint':packet}),task['id']))
    current_permission=['permission-v1']
    monkeypatch.setattr(evidence_module,'get',lambda pid,eid,remote=False:{
        'id':eid,'origin_type':'code','origin_id':'snapshot','version_current':True,
        'validity':'current','origin_version':'file-v1'})
    monkeypatch.setattr(evidence_module,'permission_stamp',lambda pid,eid:current_permission[0])
    monkeypatch.setattr(evidence_module,'for_model',lambda item:{'id':item['id'],'kind':'code_observation',
        'conditions':[],'payload':{'text':'当前源码'}})
    monkeypatch.setattr(writing_flow,'sync_manifest',lambda *args,**kwargs:args[-1])

    context={'project_evidence':[{'id':'base'}]}
    restored_result=understanding._restore_checkpoint(task,{'id':env['sid']},context,{},original,
                                                       'same-input',{'base'})
    assert restored_result and [row['id'] for row in context['project_evidence']]==['base','supplemental']

    current_permission[0]='permission-v2'
    context={'project_evidence':[{'id':'base'}]}
    assert understanding._restore_checkpoint(task,{'id':env['sid']},context,{},original,
                                              'same-input',{'base'}) is None
    assert context['project_evidence']==[{'id':'base'}]


def test_preparation_is_completed_after_optional_prewrite_nodes_and_before_draft(env,monkeypatch):
    from app.ai_graphs import chapter as chapter_graph
    from app import chapter_reading
    from app.deepagent_runtime import adapters
    from app.ai_runtime import policy

    task=tasks.enqueue(env['pid'],'write_paper',{'generation_order':[env['sid']]})
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],))
    task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    paper_writing.begin_preparation(task,env['sid'])
    section=security.require_section(env['sid'])
    observed=[]

    def phase(name):
        def run(*args):
            current=paper_writing.begin_preparation(task,section['id'])
            observed.append((name,current['status']))
            return args[-1]
        return run

    def fake_run(task_arg,section_arg,initial,operations,validate,routes=None):
        state=initial;names=[name for name,_ in operations];index=0
        while index<len(operations):
            name,operation=operations[index];state=operation(state)
            if name in (routes or {}):
                choose,targets=routes[name];target=choose(state)
                index=names.index(target) if target in targets else index+1
            else:index+=1
        return state

    monkeypatch.setattr(chapter_graph,'run',fake_run)
    monkeypatch.setattr(policy,'frozen',lambda task_arg:{'graph_version':'chapter.graph.v4'})
    monkeypatch.setattr(chapter_reading,'prepare',phase('chapter_reading'))
    monkeypatch.setattr(adapters,'prewrite',phase('deep_research'))

    def understand(task_arg,section_arg,state):
        observed.append(('understand',paper_writing.begin_preparation(task_arg,section_arg['id'])['status']))
        state['manifest']['chapter_reading_trace']=[{'loaded_sections':[]}]
        return state

    monkeypatch.setattr(tasks,'_chapter_understand',understand)

    def draft(task_arg,section_arg,state):
        observed.append(('draft',paper_writing.begin_preparation(task_arg,section_arg['id'])['status']))
        return state

    monkeypatch.setattr(tasks,'_chapter_draft',draft)
    monkeypatch.setattr(tasks,'_chapter_review',lambda task_arg,section_arg,state:state)
    monkeypatch.setattr(tasks,'event',lambda *args,**kwargs:None)
    tasks._run_chapter_pipeline(task,section,'system',{'section_catalogue':[{'section_id':'other'}]}, {}, {},None,{})

    assert observed==[('understand','preparing'),('deep_research','preparing'),('draft','ready')]


@pytest.mark.parametrize('engine',['legacy','langgraph_v1'])
def test_chapter_graph_routes_around_an_empty_optional_node(env,monkeypatch,engine):
    from app.ai_graphs import chapter as chapter_graph
    task=tasks.enqueue(env['pid'],'write',{'section_id':env['sid']})
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],))
    task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    section=security.require_section(env['sid']);observed=[]
    monkeypatch.setattr(chapter_graph,'frozen',lambda task_arg:{'engine':engine,'graph_version':'chapter.graph.v4'})
    monkeypatch.setattr('app.task_agents.call',lambda task_arg,key,name,operation,**kwargs:operation())
    def step(name):
        def run(state):observed.append(name);return {**state,name:True}
        return run
    routes={'understand':(lambda state:'draft',['reading','draft'])}
    result=chapter_graph.run(task,section,{},[('understand',step('understand')),
        ('reading',step('reading')),('draft',step('draft'))],lambda state:None,routes=routes)
    assert observed==['understand','draft']
    assert result['draft'] is True and 'reading' not in result


def test_diagnostic_frozen_binding_is_visible_in_reading_and_preflight(env):
    from app.paper_study import inventory,risks_for
    db.execute('UPDATE repository_bindings SET root_path_local=? WHERE id=?',
               ('D:/workspace/.runtime/diagnostics/frozen-source-example',env['binding']['id']))
    from app.project_source_identity import set_identity
    set_identity(env['pid'],env['binding']['id'],{'source_kind':'frozen_copy','copied_from':'D:/workspace/actual-project'})
    dossier,_=grounding.collect(env['pid'],env['snapshot']['id'],{'kind':'body'},'allowed')
    assert dossier['source_binding_kind']=='diagnostic_frozen_copy'
    inv=inventory(env['pid'],env['snapshot']['id'])
    assert inv['diagnostic_source_binding']
    project={'title':'实际课题','target_words':1000}
    risks=risks_for(project,{'question':'真实研究问题'}, {},[],inv)
    assert any(row['code']=='diagnostic_source_binding' for row in risks)


def reply(value):
    return {'text':db.dumps(value),'usage':{'input_tokens':1,'output_tokens':1},'cost':0,
            'remote_id':'synthetic','request_hash':'synthetic'}


def test_forced_understanding_only_reuses_completed_requests_from_its_own_task(monkeypatch):
    context={'project_understanding':{'hash':'verified','run_ids':['completed-run']}}
    manifest={'project_understanding_hash':'verified'}
    monkeypatch.setattr(db,'one',lambda sql,args:{'id':args[0]} if args[1]=='current-task' else None)
    assert understanding._understood_in_this_task({'id':'current-task'},context,manifest)
    assert not understanding._understood_in_this_task({'id':'new-task'},context,manifest)
    assert not understanding._understood_in_this_task({'id':'current-task'},context,{'project_understanding_hash':'changed'})


def test_preparation_checkpoint_covers_only_returned_priced_owned_responses(client,monkeypatch):
    pid=project(client);t=tasks.enqueue(pid,'write_paper',{})
    monkeypatch.setattr(tasks,'_validate_model_source_inputs',lambda *a:None)
    monkeypatch.setattr(tasks,'_validate_model_presend',lambda *a:None)
    response=security.put_blob(db.dumps({'observations':[]}).encode())
    for identity,status,cost,stage in [('known','completed',.1,'project_understanding'),
            ('unknown','outcome_unknown',None,'project_understanding'),
            ('unpriced','completed',None,'project_understanding'),
            ('draft','completed',.1,'draft'),('unreferenced','completed',.1,'project_understanding')]:
        db.execute('INSERT INTO generation_runs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (identity,t['id'],pid,status,'mock','openai',db.dumps({'writing_stage':stage,'output_blob':response}),'{}',cost,.2,None,None,db.now()))
    output={'project_understanding_checkpoint':{'version':understanding.CHECKPOINT_VERSION,'status':'complete',
            'run_ids':['known','unknown','unpriced','draft']}}
    assert understanding.checkpointed_run_ids(t,output)=={'known'}
