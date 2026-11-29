import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException

from app import db, project_map, project_retrieval, project_fact_memory
from app import section_evidence_policy as policy
from app.source_ranges import chunks
from app.writing_agent import repository, evidence
from app.writing_agent.common import state, update_state
from test_writing_agent import env  # noqa: F401


def capture(env, files):
    for path,text in files.items():
        target=env['root']/path;target.parent.mkdir(parents=True,exist_ok=True)
        target.write_text(text,encoding='utf-8',newline='')
    snapshot=repository.capture(env['pid'],env['binding']['id'])
    head=state(env['pid']);update_state(env['pid'],head['revision'],target_snapshot_id=snapshot['id'])
    return snapshot


def research(env,text='本文比较凭证撤销方法及适用条件。'):
    fid=db.uid();sid=db.uid();sha=__import__('hashlib').sha256(text.encode()).hexdigest()
    db.execute('INSERT INTO files(id,project_id,name,sha256,extension,size,role,status,created_at,egress) VALUES(?,?,?,?,?,?,?,?,?,?)',
        (fid,env['pid'],'research.txt',sha,'.txt',len(text.encode()),'research','ready',db.now(),'selected_content'))
    db.execute('INSERT INTO sources(id,file_id,locator,text,normalized,kind,method,verified) VALUES(?,?,?,?,?,?,?,?)',
        (sid,fid,'{"page":1}',text,text,'evidence','native',1))
    return evidence.create(env['pid'],{'kind':'literature','origin_type':'source','origin_id':sid})


@pytest.mark.parametrize('kind',['literature','literature_review','related_work'])
def test_literature_requires_research_original_not_code(kind):
    p=policy.resolve({'kind':kind})
    document={'id':'paper','kind':'literature','origin_type':'source','payload':{'text':'原文'}}
    result=policy.assess(p,[document])
    assert result['status']=='ready'
    assert not p['code_required']
    assert result['semantic_support']=='not_granted'


@pytest.mark.parametrize('kind',['abstract','abstract_en','introduction','requirements','system_design','conclusion','body'])
def test_non_implementation_chapters_have_no_uniform_code_minimum(kind):
    assert not policy.resolve({'kind':kind})['code_required']


def test_literature_does_not_accept_guidance_or_source_code():
    p=policy.resolve({'kind':'literature'})
    code={'id':'code','kind':'code_observation','origin_type':'code','payload':{}}
    guidance={'id':'g','kind':'material_observation','origin_type':'source',
        'payload':{'material_use':{'intent':'guidance','allowed_for_intent':True}}}
    assert policy.assess(p,[code,guidance])['status']=='needs_material'


def test_mixed_literature_claim_requires_its_implementation_source():
    p=policy.resolve({'kind':'literature'},{'required_claims':[{'id':'impl','claim_type':'implementation','statement':'本系统实现了撤销'}]})
    document={'id':'paper','kind':'literature','origin_type':'source','payload':{}}
    assert policy.assess(p,[document])['status']=='needs_material'
    code={'id':'code','kind':'code_observation','origin_type':'code','origin_id':'s','payload':{}}
    assert policy.assess(p,[document,code],snapshot_id='s')['status']=='ready'
    assert policy.assess(p,[document,code],snapshot_id='different')['status']=='needs_material'


@pytest.mark.parametrize('kind',['test_definition','code_observation','author_statement','data_result'])
def test_static_or_unverified_record_does_not_prove_execution(kind):
    p=policy.resolve({'kind':'results'})
    item={'id':'record','kind':kind,'origin_type':'artifact','payload':{'artifact_sha256':'raw','metadata':{}}}
    result=policy.assess(p,[item])
    assert result['status']=='ready_with_gaps'
    assert 'execution_record' not in result['available_source_types']


def test_executed_record_stays_bound_to_its_project_snapshot():
    item={'id':'record','kind':'test_run','origin_type':'artifact','payload':{
        'artifact_sha256':'raw','metadata':{'actual_execution':True,'snapshot_id':'s'}}}
    p=policy.resolve({'kind':'results'})
    assert policy.assess(p,[item],snapshot_id='s')['status']=='ready'
    assert policy.assess(p,[item],snapshot_id='other')['status']=='ready_with_gaps'


@pytest.mark.parametrize('text',['a\n'*400,'中文😀'*2000,'a\r\nb\r\nc\r\n','a\rb\rc','a\u2028b\u2028c'],ids=['many_lines','long_unicode_line','crlf','cr','unicode_separator'])
def test_source_chunks_reconstruct_original_and_respect_utf8(text):
    parts=list(chunks(text,max_bytes=512,max_lines=20))
    assert ''.join(text[row['char_start']:row['char_end']] for row in parts)==text
    assert all(len(text[row['char_start']:row['char_end']].encode())<=512 for row in parts)
    assert all(a['char_end']==b['char_start'] for a,b in zip(parts,parts[1:]))


def test_chinese_deep_original_and_short_business_query_are_retrievable(env):
    snapshot=capture(env,{'src/process.py':'# ordinary\n'*120+'value = "学生通过管理员审批后进入电子档案"\n'})
    hits=repository.search(env['pid'],snapshot['id'],'管理员审批')
    assert hits[0]['path']=='src/process.py'
    assert '管理员审批' in hits[0]['text']
    assert hits[0]['line_end']>100
    assert hits[0]['read_scope']=='search_preview_not_evidence'


def test_business_term_after_first_sixteen_words_and_camel_case(env):
    snapshot=capture(env,{'src/revocation.ts':'export function revokeCredential(){ return false; }'})
    query=' '.join('heading'+str(i) for i in range(20))+' revoke'
    assert any(hit['path']=='src/revocation.ts' for hit in repository.search(env['pid'],snapshot['id'],query))
    assert 'revoke' in project_retrieval.plan(query)['terms']


def test_project_owned_term_alias_reaches_english_implementation(env):
    snapshot=capture(env,{'src/billing.ts':'export function settleInvoice(){ return true; }'})
    db.set_setting('project_retrieval_aliases:'+env['pid'],{'结算发票':'settle invoice'})
    assert repository.search(env['pid'],snapshot['id'],'结算发票')[0]['path']=='src/billing.ts'


def test_project_glossary_phrase_locates_implementation_before_repeated_ui_labels(env):
    snapshot=capture(env,{
        'src/archive/degreeProgressCalculator.ts':'export function calculateDegreeProgress(){ return { total: 0 }; }\n',
        'docs/mockups/portfolio.html':'<p>成长档案 学业评估</p>\n'*50,
        'src/i18n/archive.json':'{"title":"成长档案 学业评估"}',
    })
    db.set_setting('project_retrieval_aliases:'+env['pid'],{'成长档案':'archive portfolio','学业评估':'degree progress calculator'})
    hits=repository.search(env['pid'],snapshot['id'],'成长档案 学业评估')
    assert hits[0]['path']=='src/archive/degreeProgressCalculator.ts',[(row['path'],row['channel_ranks']) for row in hits]
    assert 'translated_path_coverage' in hits[0]['channel_ranks']
    assert any(row['path']=='docs/mockups/portfolio.html' for row in hits)
    assert repository.search(env['pid'],snapshot['id'],'docs/mockups/portfolio.html')[0]['path']=='docs/mockups/portfolio.html'


def test_document_html_is_navigation_without_displacing_matching_runtime_code(env):
    snapshot=capture(env,{
        'src/approval.ts':'export const rule = "审批流程";\n',
        'docs/mockups/approval.html':'<p>审批流程</p>\n'*50,
    })
    hits=repository.search(env['pid'],snapshot['id'],'审批流程')
    assert hits[0]['path']=='src/approval.ts'


def test_all_original_chunks_can_be_observed_without_promoting_partial_lines(env):
    text='export const many = "'+'中文😀'*2000+'";\n'
    snapshot=capture(env,{'src/large.ts':text})
    parts=repository.read_chunks(env['pid'],snapshot['id'],'src/large.ts',1,1,True)
    assert len(parts)>1 and all(len(part['text'].encode())<=6000 for part in parts)
    assert ''.join(part['text'] for part in parts)==text
    items=[]
    for part in parts:
        item,receipt=project_retrieval.observe(env['pid'],snapshot['id'],'src/large.ts',part)
        items.append(item)
        assert item['payload']['char_start']==part['char_start']
        assert not item['payload']['complete_lines']
        assert receipt['reading_receipt_id']
    assert ''.join(item['payload']['text'] for item in items)==text


def test_repeated_observation_reuses_evidence_and_reading_receipt(env):
    hit=repository.search(env['pid'],env['snapshot']['id'],'enabled')[0]
    first,one=project_retrieval.observe(env['pid'],env['snapshot']['id'],hit['path'],hit)
    second,two=project_retrieval.observe(env['pid'],env['snapshot']['id'],hit['path'],hit)
    assert first['id']==second['id'] and one['reading_receipt_id']==two['reading_receipt_id']
    repository.set_egress(env['pid'],env['binding']['id'],'local_only')
    with pytest.raises(HTTPException) as error:
        project_retrieval.observe(env['pid'],env['snapshot']['id'],hit['path'],hit)
    assert error.value.status_code==403


def test_code_range_handles_validate_ownership_permission_and_current_baseline(env):
    from app import resource_refs,writing_retrieval
    candidates=project_retrieval.candidates(env['pid'],env['snapshot']['id'],'enabled',1)
    assert candidates and resource_refs.validate(env['pid'],[candidates[0]['source_ref']],remote=True)
    assert resource_refs.source_files(env['pid'],[candidates[0]['source_ref']])==[]
    bundle=writing_retrieval.read(env['pid'],env['sid'],candidates,'enabled')
    assert bundle['context_patch']['project_evidence'][0]['origin_type']=='code'
    assert bundle['primary_evidence'][0]['reading_receipt_ref']
    newer=capture(env,{'gate.ts':'export const enabled = false;\n'})
    with pytest.raises(HTTPException) as error:
        writing_retrieval.read(env['pid'],env['sid'],candidates,'enabled')
    assert error.value.detail['code']=='SNAPSHOT_MISMATCH'
    assert newer['id']!=env['snapshot']['id']


def test_native_project_channel_uses_new_source_index_without_prior_evidence(env):
    from app import writing_retrieval
    snapshot=capture(env,{'src/deep.ts':'// ordinary\n'*120+'export const credentialRevocation = true;'})
    result=writing_retrieval.search(env['pid'],env['sid'],'credential revocation',channels=['project'])
    assert any(item['kind']=='code_range' and item['snapshot_id']==snapshot['id'] for item in result['items'])
    bundle=writing_retrieval.prepare(env['pid'],env['sid'],'credential revocation')
    assert bundle['context_patch']['project_evidence']


def test_incremental_index_reuses_contents_and_concurrent_builds(env):
    before=db.one('SELECT COUNT(*) AS n FROM project_search_contents')['n']
    snapshot=repository.capture(env['pid'],env['binding']['id'])
    assert project_retrieval.ensure(env['pid'],snapshot['id'])['new_content_count']==0
    assert db.one('SELECT COUNT(*) AS n FROM project_search_contents')['n']==before
    with ThreadPoolExecutor(max_workers=3) as pool:
        results=list(pool.map(lambda _:project_retrieval.ensure(env['pid'],snapshot['id']),range(3)))
    assert all(result['status']=='ready' for result in results)


def test_source_identity_is_explicit_and_survives_snapshot_api(env):
    from app.project_source_identity import get,set_identity
    assert get(env['pid'],env['binding']['id'])['source_kind']=='working_directory'
    set_identity(env['pid'],env['binding']['id'],{'source_kind':'frozen_copy','copied_from':'D:/actual/project'})
    snapshot=repository.get_snapshot(env['pid'],env['snapshot']['id'])
    assert snapshot['source_identity']['source_kind']=='frozen_copy'
    response=env['client'].get(f"/api/v1/projects/{env['pid']}/project-retrieval")
    assert response.status_code==200,response.text
    assert response.json()['model_requests']==0
    assert response.json()['source_identity']['source_kind']=='frozen_copy'


def test_legacy_binding_is_unknown_instead_of_guessed_from_directory_name(env):
    db.execute('DELETE FROM project_source_metadata WHERE binding_id=?',(env['binding']['id'],))
    from app.project_source_identity import get
    assert get(env['pid'],env['binding']['id'])['source_kind']=='unknown'


def test_pure_literature_understanding_uses_material_originals_with_empty_code_readings(env,monkeypatch):
    from app import project_understanding,writing_flow,tasks
    item=research(env)
    section={**db.one('SELECT * FROM sections WHERE id=?',(env['sid'],)),'kind':'literature'}
    context={'operation':'generate','project':{'title':'凭证方法比较'},'section':section,
        'project_evidence':[{**evidence.for_model(item),'origin_type':'source','origin_id':item['origin_id']}],
        'project_grounding':{'snapshot_id':env['snapshot']['id'],'readings':[],'questions':[],
            'coverage':{'read_bytes':0,'read_ranges':0,'read_files':0},'candidate_files':[]}}
    calls=[]
    def call(task,system,request,manifest,**kwargs):
        calls.append(request)
        return {'text':json.dumps({'observations':[{'question_id':q['id'],'status':'observed',
            'summary':'原文比较了撤销方法与条件。','evidence_ids':q['evidence_ids'],'limitations':[]} for q in request['question_map']],
            'workflows':[],'read_requests':[],'identity_gaps':[]},ensure_ascii=False),'run_id':None}
    monkeypatch.setattr(writing_flow,'_cached_call',call)
    monkeypatch.setattr(writing_flow,'_stage_fits',lambda *args:True)
    task=tasks.enqueue(env['pid'],'write',{'section_id':env['sid'],'operation':'generate'})
    project_understanding.prepare(task,section,context,{},'writer')
    assert len(calls)==1 and calls[0]['question_map'][0]['id']=='literature_basis'
    assert context['section_evidence_assessment']['status']=='ready'
    assert context['project_understanding']['observations'][0]['evidence_ids']==[item['id']]


def test_mixed_literature_keeps_implementation_questions_and_their_actual_code(env,monkeypatch):
    from app import project_understanding,writing_flow,tasks
    paper=research(env)
    code=evidence.get(env['pid'],env['eid'],remote=True)
    section={'id':env['sid'],'kind':'literature'}
    contract={'required_claims':[{'id':'actual_gate','claim_type':'implementation','statement':'本项目实现了合取授权条件'}]}
    question={'id':'permissions','question':'合取条件在哪里落实？','evidence_ids':[code['id']],'support':'not_assessed'}
    context={'operation':'generate','project':{'title':'凭证方法与项目技术'},'section':section,'section_contract':contract,
        'project_evidence':[{**evidence.for_model(item),'origin_type':item['origin_type'],'origin_id':item['origin_id']} for item in [paper,code]],
        'project_grounding':{'snapshot_id':env['snapshot']['id'],'readings':[{'evidence_id':code['id'],'path':'gate.ts'}],
            'questions':[question],'coverage':{'read_bytes':100,'read_ranges':1,'read_files':1},'candidate_files':['gate.ts']}}
    calls=[]
    def call(task,system,request,manifest,**kwargs):
        calls.append(request)
        return {'text':json.dumps({'observations':[{'question_id':q['id'],'status':'observed','summary':'根据各问题对应的原文保留条件。',
            'evidence_ids':q['evidence_ids'],'limitations':[]} for q in request['question_map']],
            'workflows':[],'read_requests':[],'identity_gaps':[]},ensure_ascii=False),'run_id':None}
    monkeypatch.setattr(writing_flow,'_cached_call',call)
    monkeypatch.setattr(writing_flow,'_stage_fits',lambda *args:True)
    task=tasks.enqueue(env['pid'],'write',{'section_id':env['sid'],'operation':'generate'})
    project_understanding.prepare(task,section,context,{},'writer')
    assert len(calls)==1
    questions={q['id']:q['evidence_ids'] for q in calls[0]['question_map']}
    assert questions=={'literature_basis':[paper['id']],'permissions':[code['id']]}
    assert {row['id'] for row in calls[0]['project_evidence']}=={paper['id'],code['id']}
    assert context['section_evidence_policy']['code_required']
    assert {row['question_id'] for row in context['project_understanding']['observations']}=={'literature_basis','permissions'}


def test_understanding_follows_two_missing_links_with_the_configured_remaining_rounds(env,monkeypatch):
    from app import project_understanding,writing_flow,tasks
    snapshot=capture(env,{'src/entry.ts':'export const start = true;\n',
        'src/service.ts':'export const approve = true;\n','src/store.ts':'export const persist = true;\n'})
    raw=repository.read(env['pid'],snapshot['id'],'src/entry.ts',1,1,True)
    first,receipt=project_retrieval.observe(env['pid'],snapshot['id'],'src/entry.ts',raw)
    section={'id':env['sid'],'kind':'system_design'}
    context={'operation':'generate','project':{'title':'业务链调查'},'section':section,
        'project_evidence':[{**evidence.for_model(first),'origin_type':'code','origin_id':snapshot['id']}],
        'project_grounding':{'snapshot_id':snapshot['id'],'readings':[receipt],
            'questions':[{'id':'business','question':'入口如何经过服务保存数据？','evidence_ids':[first['id']]}],
            'coverage':{'read_bytes':receipt['byte_count'],'read_ranges':1,'read_files':1},
            'candidate_files':['src/entry.ts','src/service.ts','src/store.ts']}}
    db.set_setting('project_retrieval:'+env['pid'],{'max_read_rounds':2})
    calls=[]
    def call(task,system,request,manifest,**kwargs):
        assert '最多补读1轮' not in system
        calls.append(request)
        requests=[{'question_id':'business','path':path,'line_start':1,'line_end':1} for path in
            (['src/service.ts'] if len(calls)==1 else ['src/store.ts'] if len(calls)==2 else [])]
        return {'text':json.dumps({'observations':[{'question_id':q['id'],'status':'partial' if requests else 'observed',
            'summary':'仅解释已读取的链路，缺失环节继续补读。','evidence_ids':q['evidence_ids'],'limitations':[]} for q in request['question_map']],
            'workflows':[],'read_requests':requests,'identity_gaps':[]},ensure_ascii=False),'run_id':None}
    monkeypatch.setattr(writing_flow,'_cached_call',call)
    monkeypatch.setattr(writing_flow,'_stage_fits',lambda *args:True)
    task=tasks.enqueue(env['pid'],'write',{'section_id':env['sid'],'operation':'generate'})
    project_understanding.prepare(task,section,context,{},'writer')
    assert [request['remaining_read_rounds'] for request in calls]==[2,1,0]
    assert {item['payload']['path'] for item in calls[-1]['project_evidence']}=={'src/entry.ts','src/service.ts','src/store.ts'}
    assert len(context['project_understanding']['observations'][0]['evidence_ids'])==3


def test_implementation_without_code_stops_before_model(env,monkeypatch):
    from app import project_understanding,writing_flow
    section={'id':env['sid'],'kind':'implementation'}
    monkeypatch.setattr(writing_flow,'_cached_call',lambda *args,**kwargs:pytest.fail('must stop before model'))
    with pytest.raises(HTTPException) as error:
        project_understanding.prepare({'id':'t','project_id':env['pid'],'kind':'write'},section,
            {'project_evidence':[]},{},'writer')
    assert error.value.detail['code']=='EVIDENCE_INSUFFICIENT'


def test_claim_specific_project_assertion_cannot_be_supported_only_by_literature():
    context={'project_evidence':[{'id':'paper','origin_type':'source','kind':'literature','payload':{}}]}
    assert policy.claim_findings([{'text':'本系统实现了凭证撤销功能。','evidence_ids':['paper']}],context)
    assert not policy.claim_findings([{'text':'本系统计划实现凭证撤销功能。','evidence_ids':['paper']}],context)
    assert not policy.claim_findings([{'text':'文献讨论了凭证撤销机制。','evidence_ids':['paper']}],context)


def test_fact_cards_reuse_across_sections_and_invalidate_only_changed_dependency(env):
    snapshot=capture(env,{'src/a.ts':'export const alpha = true;','src/b.ts':'export const beta = false;'})
    originals=[];readings=[]
    for name in ('alpha','beta'):
        hit=repository.search(env['pid'],snapshot['id'],name)[0]
        item,receipt=project_retrieval.observe(env['pid'],snapshot['id'],hit['path'],hit)
        originals.append({**evidence.for_model(item),'origin_type':'code','origin_id':snapshot['id']});readings.append(receipt)
    questions=[{'id':name,'question':'读取'+name,'evidence_ids':[item['id']]} for name,item in zip(('alpha','beta'),originals)]
    grounding={'snapshot_id':snapshot['id'],'questions':questions,'readings':readings,'coverage':{'read_bytes':0}}
    task={'id':'one','project_id':env['pid'],'payload':'{}'};context={'project':{'title':'same'},'project_evidence':originals.copy()}
    understanding={'observations':[{'question_id':q['id'],'status':'observed','summary':q['question'],
        'evidence_ids':q['evidence_ids'],'limitations':[]} for q in questions],'workflows':[],'run_ids':[]}
    project_fact_memory.save(task,context,grounding,originals,understanding)
    result=project_fact_memory.restore({**task,'id':'another'},context,grounding,originals.copy())
    assert result['packet']['status']=='complete' and result['understanding']['fact_card_cache_hits']==2
    evidence.set_validity(env['pid'],originals[0]['id'],'revoked')
    result=project_fact_memory.restore(task,context,grounding,originals.copy())
    assert result['packet']['status']=='partial' and result['missing_question_ids']==['alpha']
    assert result['understanding']['fact_card_cache_hits']==1


def test_large_snapshot_is_paginated_beyond_old_5000_limit(env):
    files={f'bulk/module_{i:05}.py':'value = True\n' for i in range(5005)}
    snapshot=capture(env,files)
    paths=[row['relative_path'] for row in project_map.iter_files(env['pid'],snapshot['id'])]
    assert len(paths)==5006 and 'bulk/module_05004.py' in paths
    page=project_map.file_page(env['pid'],snapshot['id'],limit=1000)
    assert page['has_more'] and page['next_cursor'] and page['total']==5006


def test_policy_settings_validate_and_expose_rollback(env):
    root=f"/api/v1/projects/{env['pid']}/project-retrieval-policy"
    bad=env['client'].put(root,json={'policy':{'max_read_rounds':999}})
    assert bad.status_code==422
    good=env['client'].put(root,json={'policy':{'mode':'legacy'},'aliases':{'审批':'approve'}})
    assert good.status_code==200,good.text
    assert repository.search(env['pid'],env['snapshot']['id'],'enabled')


@pytest.mark.parametrize('path',['README.md','requirements.txt','package.json','settings.yaml','hardhat.config.ts'])
def test_repository_document_or_configuration_cannot_satisfy_implementation_requirement(path):
    item={'id':'e','kind':'code_observation','origin_type':'code','payload':{'path':path,'text':'declaration'}}
    assert policy.assess(policy.resolve({'kind':'implementation'}),[item])['status']=='needs_material'


def test_source_kind_name_cannot_promote_guidance_to_literature():
    item={'id':'e','kind':'literature','origin_type':'source','payload':{
        'source_role':'rules','material_use':{'intent':'guidance','allowed_for_intent':True}}}
    assert policy.assess(policy.resolve({'kind':'literature'}),[item])['status']=='needs_material'


def test_changed_material_use_is_rechecked_for_raw_and_model_views(env):
    item=research(env)
    db.execute("UPDATE files SET role='rules' WHERE id=?",(item['payload']['file_id'],))
    p=policy.resolve({'kind':'literature'})
    assert policy.assess(p,[item])['status']=='needs_material'
    model={**evidence.for_model(item),'origin_type':'source'}
    assert model['payload']['material_use']['intent']=='guidance'
    assert policy.assess(p,[model])['status']=='needs_material'


def test_exact_symbol_and_exact_path_keep_priority_over_generic_paths(env):
    snapshot=capture(env,{'src/a.ts':'export const vague = "settle invoice";\n',
        'src/z.ts':'export function settleInvoice(){ return true; }\n'})
    hits=repository.search(env['pid'],snapshot['id'],'settleInvoice')
    assert hits[0]['path']=='src/z.ts' and 'exact_symbol' in hits[0]['channel_ranks']
    hits=repository.search(env['pid'],snapshot['id'],'src/z.ts')
    assert hits[0]['path']=='src/z.ts' and 'exact_path' in hits[0]['channel_ranks']


def test_symbol_pagination_reaches_definitions_after_first_200(env):
    snapshot=capture(env,{'src/many.ts':'\n'.join(f'export function handler{i}(){{return {i};}}' for i in range(225))})
    base=f"/api/v1/projects/{env['pid']}/snapshots/{snapshot['id']}/symbols-page?path=src/many.ts&limit=50"
    cursor=0;symbols=[]
    while True:
        response=env['client'].get(base+'&cursor='+str(cursor));assert response.status_code==200,response.text
        page=response.json();symbols.extend(row['symbol'] for row in page['items'])
        if not page['has_more']:break
        cursor=page['next_cursor']
    assert 'handler224' in symbols
    assert any(hit['path']=='src/many.ts' for hit in repository.search(env['pid'],snapshot['id'],'handler224'))


def test_unknown_request_for_same_fact_scope_blocks_another_task(env,monkeypatch):
    from app import project_grounding,project_understanding,writing_flow,tasks
    from app.writing_agent.common import digest
    dossier,items=project_grounding.collect(env['pid'],env['snapshot']['id'],{'kind':'system_design'},'enabled')
    context={'project':{'title':'same scope'},'project_grounding':dossier,
        'project_evidence':[{**evidence.for_model(item),'origin_type':item['origin_type'],'origin_id':item['origin_id']} for item in items]}
    other=tasks.enqueue(env['pid'],'write',{'section_id':env['sid'],'operation':'generate'})
    task=tasks.enqueue(env['pid'],'write',{'section_id':env['sid'],'operation':'generate','instruction':'second'})
    stamp=digest(project_fact_memory.scope(task,context,dossier));run=db.uid()
    db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,reserved,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
        (run,other['id'],env['pid'],'outcome_unknown','synthetic','openai',db.dumps({'project_fact_scope_hash':stamp}),1,db.now()))
    monkeypatch.setattr(writing_flow,'_cached_call',lambda *a,**kw:pytest.fail('unknown work must not be repeated'))
    with pytest.raises(HTTPException) as error:
        project_understanding.prepare(task,{'id':env['sid'],'kind':'system_design'},context,{},'writer')
    assert error.value.detail['code']=='PROJECT_UNDERSTANDING_REQUEST_UNRESOLVED'
    assert db.one('SELECT status,reserved FROM generation_runs WHERE id=?',(run,))=={'status':'outcome_unknown','reserved':1}


def test_legacy_route_reads_originals_even_when_enhanced_fts_is_unavailable(env):
    from app import writing_retrieval
    db.set_setting('project_retrieval:'+env['pid'],{'mode':'legacy'})
    db.execute('DROP TABLE project_search_fts')
    candidates=writing_retrieval.search(env['pid'],env['sid'],'enabled',channels=['project'])['items']
    assert any(row['kind']=='code_range' and row['id'].startswith('s:') for row in candidates)
    bundle=writing_retrieval.read(env['pid'],env['sid'],candidates,'enabled')
    assert bundle['context_patch']['project_evidence']


def test_original_reading_is_reused_when_requested_end_was_past_eof(env):
    item=evidence.create(env['pid'],{'kind':'code_observation','origin_type':'code','origin_id':env['snapshot']['id'],
        'locator':{'path':'gate.ts','line_start':1,'line_end':2000}})
    raw=repository.read(env['pid'],env['snapshot']['id'],'gate.ts',1,2,True)
    observed,receipt=project_retrieval.observe(env['pid'],env['snapshot']['id'],'gate.ts',raw,existing=[item])
    assert observed['id']==item['id'] and receipt['line_end']==raw['line_end']


def test_pure_literature_default_preparation_does_not_require_code_index(env,monkeypatch):
    from app import writing_live,writing_retrieval,project_grounding
    from app.writing_agent import contracts
    paper=research(env)
    db.execute("UPDATE sections SET kind='literature' WHERE id=?",(env['sid'],))
    contracts.save_contract(env['pid'],env['sid'],{'goal':'比较研究方法','evidence_ids':[paper['id']]},state(env['pid'])['revision'])
    monkeypatch.setattr(project_grounding,'collect',lambda *a,**kw:pytest.fail('literature must not collect repository code'))
    monkeypatch.setattr(project_retrieval,'candidates',lambda *a,**kw:pytest.fail('default literature search must not index code'))
    section=db.one('SELECT * FROM sections WHERE id=?',(env['sid'],))
    payload,manifest,_=writing_live.prepare(env['pid'],section,'方法比较')
    assert 'project_grounding' not in payload and payload['section_evidence_assessment']['status']=='ready'
    assert manifest['project_snapshot_used'] is False
    writing_retrieval.search(env['pid'],env['sid'],'方法比较')


def test_source_object_hash_is_checked_before_text_is_returned(env):
    from app import security
    file=db.one('SELECT * FROM repository_snapshot_files WHERE snapshot_id=?',(env['snapshot']['id'],))
    security.safe_object(file['blob_sha256']).write_bytes(b'changed object')
    with pytest.raises(HTTPException) as error:
        repository.read(env['pid'],env['snapshot']['id'],file['relative_path'],1,2)
    assert error.value.detail['code']=='SOURCE_HASH_MISMATCH'


def test_java_source_has_lexical_retrieval_and_explicit_structure_limit(env):
    snapshot=capture(env,{'src/Approval.java':'// 订单审批需要管理员\npublic class Approval { public boolean approve() { return true; } }\n'})
    hits=repository.search(env['pid'],snapshot['id'],'订单审批')
    assert hits[0]['path']=='src/Approval.java'
    assert hits[0]['parse_state']=='structural_only'
