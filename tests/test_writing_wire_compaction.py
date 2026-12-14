"""Exact wire aliases reduce copies without changing local evidence contracts."""
from copy import deepcopy
import json

import pytest

from test_workbench import client,project
from app import db,provider,tasks,writing_flow
from app.writing_agent.common import digest
from app.writing_request import (compact_model_context,expand_model_context,
                                pack,WIRE_FIELD)


def text_reference(wire,value):
    """Inspect either wire representation without weakening source assertions."""
    if '_wtr' in value:
        index,start,end=value['_wtr']
        return wire[WIRE_FIELD]['text_sources'][index],start,end
    record=value['_writing_text_ref']
    return record['path'],record['value_start_cp'],record['value_end_cp']


def context_fixture():
    first='只有在授权条件满足时才可使用该方法，不能据此证明本项目已运行。'*100
    second='未测量的区间不构成实验结果，必须保留否定及适用条件。'*80
    joined=first+'\n\n[独立读取范围；未读取的间隔不作为证据]\n\n'+second
    return {'rules':'必须保留所有限定与否定。'*80,
        'paper_draft_sections':[{'section_id':'prior','text':joined}],
        'candidate_paragraphs':[{'text':first}],
        'claims':[{'claim_id':'claim','text':first}],
        'knowledge_units':[{'unit_id':'u','file_id':'f','text':joined,
            'scope':'disjoint_read_observations',
            'read_observations':[{'unit_id':'u','char_start':100,'char_end':100+len(first),'text':first},
                                 {'unit_id':'u','char_start':9000,'char_end':9000+len(second),'text':second}]}],
        'document_readings':[{'reading_id':'reading','version':'v','intent':'research',
            'semantic_support':'unknown','passages':[{'unit_id':'u','text':first,'char_start':100,'char_end':100+len(first)}]}],
        'knowledge_context':{'wiki':[{'id':'derived','text':'这是唯一的综合内容，不能凭文本别名认定为已验证来源。'*35,
            'semantic_support':'not_checked'}],
            'graph':{'assertions':[{'id':'assertion','proposition':{'statement':first},
                'attribution':'outside_research','support_state':'unknown',
                'evidence':[{'scope_json':db.dumps({'observation_id':'observation','quote':first})}]}]}}}


def test_wire_view_is_fully_reversible_and_canonical_input_types_stay_intact():
    original=context_fixture();before=deepcopy(original)
    wire=compact_model_context(original)
    assert original==before
    assert expand_model_context(wire)==before
    assert len(db.dumps(wire).encode())<len(db.dumps(original).encode())*.65
    for key in ('rules','paper_draft_sections','candidate_paragraphs','claims'):
        assert wire[key]==original[key]
    assert isinstance(original['knowledge_context']['graph']['assertions'][0]['proposition']['statement'],str)
    assert isinstance(original['knowledge_units'][0]['read_observations'][0]['text'],str)
    assert original['knowledge_units'][0]['text']==wire['knowledge_units'][0]['text']
    assert wire[WIRE_FIELD].get('text_reference_count',wire[WIRE_FIELD].get('text_references'))
    assert wire[WIRE_FIELD]['json_strings']


def test_revision_secondary_views_reference_literal_manuscript_and_keep_rule_conditions():
    paragraph='学生仅能按授权范围披露信息，缺少运行记录时不能宣称验证通过。😀'*50
    instruction='保留原文依据、范围和未核查状态。'*60
    rule='正文和图表说明必须解释适用条件，不把静态设计当成实测结果。'*50
    context={'existing_text':paragraph+'\n下一段原文。', 'instruction':instruction,
        'rules':'[rule] '+rule, 'investigation':{'topic':'修订要求：'+instruction},
        'paper_draft_sections':[{'section_id':'prior','text':paragraph,'status':'unverified'}],
        'existing_blocks':[{'node_id':'block','text':paragraph,'protected':False}],
        'candidate_revision_context':{'text':paragraph+'\n下一段原文。','status':'unverified'},
        'paper_revision':{'instruction':instruction},
        'manuscript_state':{'sections':[{'navigation_sentences':[paragraph]}]},
        'available_visuals':[{'id':'asset','explanation':paragraph}],
        'rule_applications':[{'id':'rule','statement':rule,'modality':'mandatory',
            'conditions':{'scope_note':'仅限正文，不包括他人范例'},'applies_to':['body']}]}
    before=deepcopy(context);wire=compact_model_context(context)
    assert expand_model_context(wire)==before and context==before
    for key in ('existing_text','instruction','rules','investigation','paper_draft_sections'):
        assert wire[key]==before[key]
    assert len(db.dumps(wire).encode())<len(db.dumps(context).encode())*.6
    assert text_reference(wire,wire['existing_blocks'][0]['text'])[0]=='/existing_text'
    rule_view=wire['rule_applications'][0]
    assert text_reference(wire,rule_view['statement'])[0]=='/rules'
    assert rule_view['conditions']==before['rule_applications'][0]['conditions']
    assert rule_view['modality']=='mandatory' and rule_view['applies_to']==['body']


def test_lossless_revision_views_fit_without_reducing_followup_reserve():
    text='当前章节完整原文；不能增加证据强度，也不能删除任何否定或适用条件。'*2200
    context={'rules':'保留全文和明确选择的依据。','references':[], 'sources':[],
        'knowledge_units':[], 'document_readings':[], 'evidence_gaps':[],
        'paper_context':{'complete':True},
        'existing_text':text,'existing_blocks':[{'node_id':'n','text':text}],
        'candidate_revision_context':{'text':text,'status':'unverified'},
        'paper_draft_sections':[{'section_id':'prior','text':'其他章节也必须保留。'}]}
    knowledge={'knowledge_units':[],'sources':[],'document_readings':[],
               'selected_unit_ids':[],'knowledge_refs':[],'gaps':[]}
    before=deepcopy(context);reserve=165888;output=16384
    limit=len(db.dumps(compact_model_context(context)).encode())+reserve+output+4096
    assert len(db.dumps(context).encode())+reserve+output>limit
    report=pack(context,knowledge,'系统约束',{'context_limit':limit,
        'max_output_tokens':output,'reserved_followup_input':reserve})
    assert report['reserved_followup_input']==reserve
    assert report['input_upper_bound']+output+reserve<=limit
    assert report['manuscript_complete'] and not report['deferred_documents']
    for key in ('rules','existing_text','existing_blocks','candidate_revision_context','paper_draft_sections'):
        assert context[key]==before[key]


def test_disjoint_ranges_are_not_joined_or_replaced_by_an_unread_interval():
    context=context_fixture();observations=context['knowledge_units'][0]['read_observations']
    invented=observations[0]['text']+observations[1]['text']
    context['knowledge_context']['not_a_provided_interval']=invented
    wire=compact_model_context(context)
    # Neither contiguous source string contains this text across the read gap.
    assert wire['knowledge_context']['not_a_provided_interval']==invented
    assert expand_model_context(wire)['knowledge_units'][0]['read_observations']==observations
    restored=expand_model_context(wire)
    assert restored['document_readings'][0]['semantic_support']=='unknown'
    assert restored['knowledge_context']['graph']['assertions'][0]['support_state']=='unknown'
    assert restored['knowledge_context']['graph']['assertions'][0]['attribution']=='outside_research'


def test_unique_navigation_and_noncanonical_json_string_remain_complete():
    context=context_fixture();scope=' { "quote": '+json.dumps('唯一的条件与否定。'*100,ensure_ascii=False)+' } '
    context['knowledge_context']['unique_scope_json']=scope
    original=deepcopy(context)
    wire=compact_model_context(context)
    assert wire['knowledge_context']['unique_scope_json']==scope
    assert wire['knowledge_context']['wiki']==context['knowledge_context']['wiki']
    assert expand_model_context(wire)==original


def test_encoded_view_is_idempotent_and_does_not_overwrite_caller_reserved_data():
    context=context_fixture();wire=compact_model_context(context)
    assert compact_model_context(wire)==wire
    context[WIRE_FIELD]={'caller':'do not overwrite'}
    assert compact_model_context(context)==context


def test_modified_wire_reference_cannot_restore_different_text():
    wire=compact_model_context(context_fixture())
    target=wire['document_readings'][0]['passages'][0]['text']
    if '_wtr' in target:target['_wtr'][2]-=1
    else:target['_writing_text_ref']['value_end_cp']-=1
    with pytest.raises(ValueError,match='hash does not match'):
        expand_model_context(wire)


@pytest.mark.parametrize('mutation',['source','range','literal','index'])
def test_compact_context_detects_tampering_of_any_reconstructed_value(mutation):
    wire=compact_model_context(context_fixture())
    assert wire[WIRE_FIELD]['schema']=='writing.wire.compact_text.v3'
    if mutation=='source':wire[WIRE_FIELD]['text_sources'][0]='/rules'
    elif mutation=='range':wire['document_readings'][0]['passages'][0]['text']['_wtr'][2]-=1
    elif mutation=='index':wire['document_readings'][0]['passages'][0]['text']['_wtr'][0]=-1
    else:wire['rules']+='删除了原始条件'
    with pytest.raises(ValueError):expand_model_context(wire)


def test_compact_literal_collision_is_preserved_in_walked_and_protected_fields():
    context=context_fixture()
    context['knowledge_context']['literal']={'_wtr':[0,1,2]}
    context['claims'].append({'literal':{'_wtr':[0,1,2]}})
    context['unwalked']={'literal':{'_wtr':['original-data',{'_wtr':[3,4,5]}]}}
    wire=compact_model_context(context)
    assert wire[WIRE_FIELD]['schema']=='writing.wire.compact_text.v3'
    assert expand_model_context(wire)==context


@pytest.mark.parametrize('schema',['writing.wire.exact_text.v1','writing.wire.exact_values.v2'])
def test_legacy_wire_formats_still_decode_exactly(schema):
    import hashlib
    text='原文限定条件😀，不能据此推断本项目测试通过。'
    wire={'rules':text,'document_readings':[{'text':{'_writing_text_ref':{
        'path':'/rules','value_start_cp':0,'value_end_cp':len(text),
        'sha256':hashlib.sha256(text.encode()).hexdigest()}}}],
        WIRE_FIELD:{'schema':schema,'text_references':['/document_readings/0/text'],'json_strings':[]}}
    expected={'rules':text,'document_readings':[{'text':text}]}
    if schema.endswith('v2'):
        condition={'scope_note':'完整保留适用例外'}
        wire['rule_applications']=[{'conditions':{'_writing_value_ref':0}}]
        wire[WIRE_FIELD].update(value_references={'conditions':[0]},shared_values=[{
            'value':condition,'sha256':hashlib.sha256(db.dumps(condition).encode()).hexdigest()}])
        expected['rule_applications']=[{'conditions':condition}]
    assert expand_model_context(wire)==expected


def applicability_context():
    condition={'field':'operation','op':'in','value':['generate','revise','translate'],
        'scope_note':'仅用于当前章节中的文献对比，不能把其他论文的正例当作本项目成果。',
        'source_conditions':['原文的例外、否定和数量限制必须逐条保留。']}
    targets=[{'kind':'literature_review','target':'本章适用内容'},
             {'kind':'methodology','target':'本章相关技术部分'}]
    return {'rules':'原始规则必须完整保留。'*60,'rule_applications':[
        {'id':str(index),'source_id':'source-'+str(index),'modality':'mandatory' if index%2 else 'recommended',
         'statement':'规则'+str(index),'conditions':deepcopy(condition),'applies_to':deepcopy(targets)}
        for index in range(60)]}


def test_repeated_rule_applicability_is_lossless_and_does_not_merge_authority():
    context=applicability_context();context['rule_applications'][-1]['conditions']['scope_note']='只用于摘要，保留这项独有例外。'
    original=deepcopy(context);wire=compact_model_context(context)
    assert context==original and expand_model_context(wire)==original
    assert wire['rules']==context['rules']
    assert len(db.dumps(wire).encode())<len(db.dumps(context).encode())*.6
    for before,after in zip(context['rule_applications'],wire['rule_applications']):
        assert {k:after[k] for k in ('id','source_id','modality')}=={k:before[k] for k in ('id','source_id','modality')}
    assert wire['rule_applications'][-1]['conditions']==context['rule_applications'][-1]['conditions']


def test_changed_shared_rule_condition_or_invalid_index_is_rejected():
    wire=compact_model_context(applicability_context())
    altered=deepcopy(wire)
    altered[WIRE_FIELD]['shared_values'][0]['value']['scope_note']='错误地删除了限制。'
    with pytest.raises(ValueError,match='shared value hash'):
        expand_model_context(altered)
    wire['rule_applications'][0]['conditions']['_writing_value_ref']=-1
    with pytest.raises(ValueError,match='reference index'):
        expand_model_context(wire)


def test_shared_rule_values_fit_without_dropping_selected_author_drafts():
    context=applicability_context();text='这是作者旧稿的完整限定范围，不能据旧稿声称实际测试通过。'*100
    context.update(references=[],sources=[],knowledge_units=[],document_readings=[],evidence_gaps=[],
        paper_context={'complete':True},writing_examples=[{'file_id':'draft','reading_id':'question-bound',
            'passages':[{'unit_id':'author-unit','text':text,'char_start':100,'char_end':100+len(text)}],
            'semantic_context_status':'unassessed'}])
    knowledge={'knowledge_units':[],'sources':[],'document_readings':[],
        'selected_unit_ids':[],'knowledge_refs':[],'gaps':[]}
    before=deepcopy(context);reserve=165888;output=12048
    limit=len(db.dumps(compact_model_context(context)).encode())+reserve+output+4096
    assert len(db.dumps(context).encode())+reserve+output>limit
    report=pack(context,knowledge,'所有条件保持原样。',{'context_limit':limit,
        'max_output_tokens':output,'reserved_followup_input':reserve})
    assert report['input_upper_bound']+output+reserve<=limit
    assert report['reserved_followup_input']==reserve and not report['deferred_documents']
    assert context['writing_examples']==before['writing_examples']
    assert context['rule_applications']==before['rule_applications']
    assert expand_model_context(compact_model_context(context))==context


def test_reference_contract_never_increases_a_small_request():
    text='仅保留同一范围原文，不新增支持结论。'*6
    context={'knowledge_units':[{'unit_id':'u','file_id':'f','text':text}],
             'knowledge_context':{'copy':text}}
    wire=compact_model_context(context)
    assert len(db.dumps(wire).encode())<=len(db.dumps(context).encode())
    assert expand_model_context(wire)==context


def structured_context():
    context=context_fixture()
    context['existing_text']='完整正文及其限定条件必须原样保留。'*6000
    locator={'page':7,'ranges':[{'start':index,'end':index+1,'x':index/100,
        'y':0.3,'width':0.4,'height':0.05,'source_id':'original-source'} for index in range(24)]}
    context['project_evidence']=[{'id':str(index),'locator':deepcopy(locator),
        'text':'每条观察保留独立编号和同一原文定位。','status':'static_only'} for index in range(80)]
    context['literal_markers']={'_pr':[0,{'_paper_review_value_ref':3}],
        '_paper_review_value_ref':0}
    return context


def test_structured_writing_restores_objects_before_text_pointers_and_keeps_literals(monkeypatch):
    from app import ai_cache_policy
    monkeypatch.setattr(ai_cache_policy,'settings',lambda:dict(ai_cache_policy.DEFAULTS))
    original=structured_context();before=deepcopy(original)
    wire=compact_model_context(original)
    assert wire[WIRE_FIELD]['schema']=='writing.wire.structured_text.v4'
    assert expand_model_context(wire)==before and original==before
    assert compact_model_context(wire)==wire
    assert len(db.dumps(wire).encode())<len(db.dumps(before).encode())
    from app import prompt_layout
    task={'payload':{'prompt_layout_version':'cache_v2'}}
    _,actual,_=prompt_layout.prepare(task,'全部规则',original,'draft')
    assert expand_model_context(actual)==prompt_layout._ordered(original)


@pytest.mark.parametrize('mutation',['record','text_metadata','order','literal'])
def test_structured_writing_rejects_tampering_at_both_encoding_layers(mutation):
    wire=compact_model_context(structured_context())
    if mutation=='record':wire['_paper_review_wire']['values'][0]['sha256']='0'*64
    elif mutation=='text_metadata':wire[WIRE_FIELD]['text_wire_metadata']['canonical_sha256']='0'*64
    elif mutation=='order':wire[WIRE_FIELD]['restore_order'].reverse()
    else:wire['existing_text']+='删除条件'
    with pytest.raises(ValueError):expand_model_context(wire)


def test_pack_uses_wire_size_without_dropping_mandatory_originals_or_navigation():
    text='完整方法、前提与否定。'*300
    unit={'unit_id':'unit','file_id':'file','text':text,'scope':'full_parsed_document_text','locator':{}}
    knowledge={'knowledge_units':[deepcopy(unit)],'sources':[],'selected_unit_ids':['unit'],
        'document_readings':[],'gaps':[],'knowledge_refs':[{'type':'assertion','id':'a','version':'v'}]}
    context={'rules':'规则正文。','references':[{'id':'book','file_id':'file'}],
        'sources':[],'knowledge_units':[deepcopy(unit)],'evidence_gaps':[],
        'paper_context':{'complete':True},'paper_draft_sections':[{'text':'全部已保存正文。'*200}],
        'knowledge_context':{'graph':{'assertions':[{'proposition':{'statement':text},
            'evidence':[{'scope_json':db.dumps({'quote':text,'observation_id':'o'})}]}]},
            'scope_note':'派生导航不自动证明来源支持。'},'writing_examples':[]}
    before=deepcopy(context);original_knowledge=deepcopy(knowledge)
    wire=compact_model_context(context)
    limit=len(db.dumps(wire).encode())+2200
    assert limit<len(db.dumps(context).encode())
    report=pack(context,knowledge,'写作',{'context_limit':limit,'max_output_tokens':1000})
    assert context['knowledge_context']==before['knowledge_context']
    assert context['knowledge_units'][0]['text']==text
    assert context['paper_draft_sections']==before['paper_draft_sections']
    assert knowledge==original_knowledge and not report['deferred_documents']
    assert report['input_upper_bound']+1000<=limit
    assert report['wire_compaction']['saved_bytes']>0


def test_model_serialization_uses_wire_view_but_hash_and_guard_keep_canonical_input(client,monkeypatch):
    pid=project(client)
    # This isolates lossless serialization and its canonical hash from the
    # independently tested default skill prompt and its additional input cost.
    db.set_setting('skills:'+pid,{'enabled':False})
    task=tasks.enqueue(pid,'write',{})
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],))
    task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    context=context_fixture();before=deepcopy(context);manifest={'request_options':{'max_output_tokens':1000}}
    cfg={**provider.DEFAULT,'context_limit':len(db.dumps(compact_model_context(context)).encode())+3000,
         'max_output_tokens':1000};db.set_setting('provider',cfg)
    captured=[]
    def call(task,system,user,meta):
        wire=json.loads(user);assert WIRE_FIELD in wire
        assert expand_model_context(wire)==before
        captured.append(meta)
        return {'text':'{"ok":true}'}
    monkeypatch.setattr(tasks,'model_call',call)
    writing_flow._cached_call(task,'系统约束',context,manifest,stage='draft')
    expected=digest([writing_flow.VERSION,'系统约束',writing_flow.stable_input(context),None,
                     provider.config(),'draft',0,manifest['request_options']])
    assert captured[0]['writing_flow_request_hash']==expected
    assert context==before


def test_cached_stage_budgets_and_hashes_the_effective_skill_prompt(client,monkeypatch):
    from fastapi import HTTPException
    from app.skill_runtime import enrich
    pid=project(client);task=tasks.enqueue(pid,'write',{})
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],))
    task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    context=context_fixture();before=deepcopy(context)
    manifest={'request_options':{'max_output_tokens':1000}}
    cfg={**provider.DEFAULT,'context_limit':len(db.dumps(compact_model_context(context)).encode())+3000,
         'max_output_tokens':1000};db.set_setting('provider',cfg)
    captured=[]
    def call(task,system,user,meta):
        captured.append((system,meta));return {'text':'{"ok":true}'}
    monkeypatch.setattr(tasks,'model_call',call)
    with pytest.raises(HTTPException) as error:
        writing_flow._cached_call(task,'系统约束',context,manifest,stage='draft')
    assert error.value.detail['code']=='WRITING_CONTEXT_BUDGET_EXCEEDED'
    assert not captured and context==before
    # A separate small input fits the same unchanged capacity; its cache key
    # must bind the actual skill instructions, not merely the base prompt.
    small={'rules':'必要条件不可删除。'}
    actual_system,_=enrich(task,'系统约束','',{'writing_stage':'draft'})
    writing_flow._cached_call(task,'系统约束',small,manifest,stage='draft')
    expected=digest([writing_flow.VERSION,actual_system,writing_flow.stable_input(small),None,
                     provider.config(),'draft',0,manifest['request_options']])
    assert len(captured)==1 and '技能 academic-expression' in captured[0][0]
    assert captured[0][1]['writing_flow_request_hash']==expected
    assert captured[0][1]['skills_usage']


def test_manuscript_navigation_shares_exact_text_without_merging_revision_scopes():
    text='当前章完整原文；结论尚未验证，不可提升证据强度。'*350
    excerpt=text[35:1800]
    context={'rules':'完整保留适用条件。','existing_text':text,
        'current_section_context':{'section_id':'current','revision_id':'current-v2',
            'text':text,'scope':'full_manuscript_section','partial':False},
        'section_catalogue':[
            {'section_id':sid,'revision_id':revision,'evidence':False,
             'scope':'catalogue_and_selected_paragraphs',
             'navigation':{'paragraphs':[{'node_id':node,'text':excerpt}],
                           'literal':{'_wtr':[0,1,2]}}}
            for sid,revision,node in [('a','a-v1','node-a'),('b','b-v3','node-b')]],
        'manuscript_anchor_index':{'evidence':False,'entries':[
            {'section_id':'a','revision_id':'a-v1','node_id':'node-a','text':excerpt},
            {'section_id':'b','revision_id':'b-v3','node_id':'node-b','text':excerpt}]}}
    before=deepcopy(context)
    wire=compact_model_context(context)
    assert context==before and expand_model_context(wire)==before
    assert wire['existing_text']==text
    assert wire['current_section_context']==before['current_section_context']
    assert len(db.dumps(wire).encode())<len(db.dumps(before).encode())
    for row,original in zip(wire['section_catalogue'],before['section_catalogue']):
        assert row['section_id']==original['section_id']
        assert row['revision_id']==original['revision_id'] and row['evidence'] is False
    corrupted=deepcopy(wire);corrupted['existing_text']+='改变限定条件'
    with pytest.raises(ValueError):expand_model_context(corrupted)


def test_navigation_aliases_fit_with_full_originals_and_unchanged_followup_reserve():
    text='原始论文当前章全文，未验证内容仍需核对。'*2200
    context={'rules':'保留全部原文。','existing_text':text,
        'current_section_context':{'section_id':'current','revision_id':'v1','text':text},
        'section_catalogue':[{'section_id':'prior','revision_id':'p1','evidence':False,
            'navigation':{'first':text[:9000],'last':text[-9000:]}}],
        'sources':[],'knowledge_units':[],'document_readings':[],
        'references':[],'evidence_gaps':[],'paper_context':{'complete':True}}
    knowledge={'sources':[],'knowledge_units':[],'document_readings':[],
               'selected_unit_ids':[],'knowledge_refs':[],'gaps':[]}
    before=deepcopy(context);reserve=165888;output=12048
    limit=len(db.dumps(compact_model_context(context)).encode())+reserve+output+4096
    assert len(db.dumps(context).encode())+reserve+output>limit
    report=pack(context,knowledge,'写作约束',{'context_limit':limit,
        'max_output_tokens':output,'reserved_followup_input':reserve})
    assert report['reserved_followup_input']==reserve
    assert report['input_upper_bound']+reserve+output<=limit
    for key in ('existing_text','current_section_context','section_catalogue'):
        assert context[key]==before[key]
    assert expand_model_context(compact_model_context(context))==context


def test_plan_and_project_aliases_preserve_task_dependencies_conditions_and_gaps():
    text='仅根据本次实际读取的原文描述机制，静态代码不能证明部署验收成功。'*90
    context={'instruction':text,'rules':'适用条件、例外和强度完整保留。',
        'existing_text':'已有正文不作为新证据。',
        'project':{'title':'author-approved-title','brief':{'description':text}},
        'thesis_core':{'question':text,'status':'author_confirmed'},
        'writing_brief':{'points':[{'id':'point','text':text,'required':True}]},
        'argument_plan':{'paragraphs':[{'id':'paragraph','claim':text,'status':'unverified'}]},
        'paper_plan':{'revision_id':'accepted','tasks':[{'id':'task','question':text}],
            'requirements':[{'id':'req','text':text,'condition':{'only':'implementation'},
                             'exception':'literature','required':True}],
            'visuals':[{'id':'visual','requirement_ids':['req']}],
            'dependencies':[{'producer':'req','consumer':'task'}]},
        'project_input_gaps':[{'id':'gap','reason':text,'status':'missing'}],
        'guidance_gaps':[{'id':'guidance','reason':text,'resolved':False}]}
    before=deepcopy(context);wire=compact_model_context(context)
    assert context==before and expand_model_context(wire)==before
    assert wire['instruction']==text and wire['rules']==before['rules']
    assert len(db.dumps(wire).encode())<len(db.dumps(before).encode())*.5
    modified=deepcopy(wire)
    modified['instruction']+='条件已改变'
    with pytest.raises(ValueError):expand_model_context(modified)
