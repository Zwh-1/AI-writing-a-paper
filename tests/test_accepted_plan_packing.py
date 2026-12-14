from copy import deepcopy
import pytest
from fastapi import HTTPException
from test_writing_request import readings,request
from app.writing_request import pack


def under_pressure(context,knowledge):
    try:pack(context,knowledge,'写作',{'context_limit':300,'max_output_tokens':64})
    except HTTPException as error:
        assert error.status_code==422


def test_accepted_dictionary_plan_stays_complete_when_capacity_is_exceeded():
    knowledge=readings('必须保留的原文及其限定条件。'*20,selected=True)
    context=request(knowledge)
    plan={'revision_id':'accepted','research_question':'研究问题',
          'tasks':[{'id':'task','question':'解释机制'}],
          'requirements':[{'id':'req','text':'仅依据原文'}],
          'visuals':[{'id':'visual','requirement_ids':['req']}],
          'dependencies':[{'producer':'req','consumer':'task'}]}
    context['paper_plan']=deepcopy(plan)
    under_pressure(context,knowledge)
    assert context['paper_plan']==plan


def test_legacy_chapter_templates_can_still_compact_without_losing_goals():
    knowledge=readings('必须保留的原文。'*20,selected=True)
    context=request(knowledge)
    context['paper_plan']=[{'section_id':'section','goal':'解释机制',
                            'paragraph_plan':[{'purpose':'机制'}]}]
    under_pressure(context,knowledge)
    assert context['paper_plan']==[{'section_id':'section','goal':'解释机制'}]


def test_accepted_plan_pins_previously_automatic_original_through_every_packing_pass():
    knowledge=readings('原文。',selected=True)
    context=request(knowledge)
    required={'id':'plan-original','origin_type':'code','file_id':'plan-file',
              'payload':{'text':'计划指定的完整原文及其限制。'*90}}
    context['project_evidence']=[{'id':'first','origin_type':'code','payload':{'text':'入口。'}},required]
    context['automatic_project_evidence_ids']=['first','plan-original']
    context['paper_plan']={'requirements':[{'id':'requirement','evidence_ids':['plan-original']}],
                           'tasks':[{'id':'task','evidence_requirement_ids':['requirement']}]}
    from copy import deepcopy
    original=deepcopy(required)
    with pytest.raises(HTTPException) as error:
        pack(context,knowledge,'写作',{'context_limit':300,'max_output_tokens':64})
    assert error.value.detail['code']=='WRITING_CONTEXT_BUDGET_EXCEEDED'
    assert next(row for row in context['project_evidence'] if row['id']=='plan-original')==original
    assert 'plan-original' not in error.value.detail['context_budget']['automatic_project_evidence_ids']
    assert not any(row.get('evidence_id')=='plan-original' for row in error.value.detail['context_budget']['deferred_documents'])


def test_missing_accepted_plan_original_is_blocked_before_packing():
    knowledge=readings('原文。',selected=True);context=request(knowledge)
    context['paper_plan']={'requirements':[{'id':'requirement','evidence_ids':['missing']}]}
    with pytest.raises(HTTPException) as error:
        pack(context,knowledge,'写作',{'context_limit':100000,'max_output_tokens':64})
    assert error.value.detail['code']=='PLAN_CONTEXT_INCOMPLETE'
    assert error.value.detail['missing_evidence_ids']==['missing']


def test_plan_originals_and_full_dependency_text_precede_optional_navigation():
    from app import db
    from app.writing_request import compact_model_context
    knowledge={'knowledge_units':[],'sources':[],'document_readings':[],
               'selected_unit_ids':[],'knowledge_refs':[],'gaps':[]}
    original={'id':'plan','origin_type':'code','payload':{'text':'必需的源码原文和限制。'*350}}
    full={'section_id':'upstream','revision_id':'up-v1','scope':'full_required_dependency',
          'text':'明确依赖章的完整正文。'*250}
    context={'section':{'kind':'implementation'},'rules':'全部强制规则。',
        'existing_text':'当前章的完整正文。'*300,'related_sections':[full],
        'project_evidence':[original],'automatic_project_evidence_ids':['plan'],
        'paper_plan':{'requirements':[{'id':'req','evidence_ids':['plan']}]},
        'sources':[],'knowledge_units':[],'document_readings':[],
        'references':[],'evidence_gaps':[],'paper_context':{'complete':False},
        'section_catalogue':[{'section_id':str(i),'revision_id':'v'+str(i),
          'title':'其他章'+str(i),'scope':'catalogue_and_selected_paragraphs',
          'read_tool':'read_section','evidence':False,
          'navigation':{'extracts':[{'text':('其他章'+str(i)+'的自动导航原文。')*900}],
                        'complete':False}} for i in range(4)]}
    before=deepcopy(context);reserve=2048;output=1200
    minimum=deepcopy(context)
    for row in minimum['section_catalogue']:
        row.pop('navigation');row['scope']='catalogue_only'
    limit=len(db.dumps(compact_model_context(minimum)).encode())+reserve+output+7000
    assert len(db.dumps(compact_model_context(context)).encode())+reserve+output>limit
    report=pack(context,knowledge,'写作',{'context_limit':limit,'max_output_tokens':output,
                                        'reserved_followup_input':reserve})
    assert context['project_evidence']==[original]
    assert context['existing_text']==before['existing_text'] and context['related_sections']==[full]
    assert report['deferred_chapter_navigation']
    assert report['input_upper_bound']+reserve+output<=limit
    deferred={r['section_id'] for r in report['deferred_chapter_navigation']}
    for row in context['section_catalogue']:
        assert row['revision_id']=='v'+row['section_id'] and row['evidence'] is False
        if row['section_id'] in deferred:
            assert row['scope']=='catalogue_only' and 'navigation' not in row
            assert row['read_tool']=='read_section'
