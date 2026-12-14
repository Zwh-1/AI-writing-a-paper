from copy import deepcopy
import pytest
from fastapi import HTTPException
from app import project_understanding as understanding, paper_plan_runtime


def evidence(identity,kind='code'):
    return {'id':identity,'origin_type':kind,'payload':{'text':'原始范围及限定条件：'+identity},
            'locator':{'line_start':1,'line_end':3},'semantic_support':'not_assessed'}


def test_stage_includes_plan_originals_beside_grounding_and_recovery(monkeypatch):
    originals=[evidence(key) for key in ('ground','plan','material','recovery','unrelated')]
    context={'project_evidence':originals,'chapter_materials':{'required_evidence_ids':['material']}}
    grounding={'readings':[{'evidence_id':'ground'}],'questions':[],'coverage':{}}
    manifest={'paper_plan':{'revision_id':'accepted','section_id':'section','semantic_hash':'hash',
                            'required_evidence_ids':['plan']},
              'task_scoped_recovery_evidence_ids':['recovery']}
    before=deepcopy((context,grounding,manifest))
    selected=understanding._stage_originals(context,grounding,manifest)
    assert [row['id'] for row in selected]==['ground','plan','material','recovery']
    assert selected==originals[:4] and (context,grounding,manifest)==before
    request=understanding._base_request({}, {'id':'section'},context,grounding,selected)
    monkeypatch.setattr(paper_plan_runtime.plans,'validate_current',lambda *a,**k:{})
    monkeypatch.setattr(paper_plan_runtime,'semantic_hash',lambda *a:'hash')
    paper_plan_runtime.validate_manifest('project',manifest,context=request)
    request['project_evidence']=[row for row in selected if row['id']!='plan']
    with pytest.raises(HTTPException) as error:
        paper_plan_runtime.validate_manifest('project',manifest,context=request)
    assert error.value.detail['code']=='PLAN_CONTEXT_INCOMPLETE'


def test_restored_grounding_keeps_plan_and_supplemental_originals():
    context={'project_evidence':[evidence(key) for key in ('plan','supplement','material','document')]}
    restored={'readings':[{'evidence_id':'supplement'}],'document_evidence_ids':['document'],
              'chapter_materials':{'required_evidence_ids':['material']}}
    manifest={'paper_plan':{'required_evidence_ids':['plan']}}
    selected=understanding._stage_originals(context,restored,manifest)
    assert selected==context['project_evidence']


@pytest.mark.parametrize('unread',[None,{'id':'plan','text':'only a catalogue entry'}])
def test_missing_plan_original_still_blocks_without_fetching_or_inventing(unread):
    context={'project_evidence':[evidence('ground')]+([unread] if unread else [])}
    before=deepcopy(context)
    with pytest.raises(HTTPException) as error:
        understanding._stage_originals(context,{'readings':[{'evidence_id':'ground'}]},
                                      {'paper_plan':{'required_evidence_ids':['plan']}})
    assert error.value.detail['code']=='PLAN_CONTEXT_INCOMPLETE'
    assert error.value.detail['missing_evidence_ids']==['plan']
    assert context==before


def test_understanding_request_preserves_accepted_scope_and_actual_upstream_text():
    context={'paper_plan':{'revision_id':'accepted','tasks':[{'id':'task'}]},
        'paper_plan_upstream':[{'section_id':'up','task_ids':['before'],
                                'text':'实际消费的完整上游正文。','scope':'whole_section'}]}
    before=deepcopy(context)
    request=understanding._base_request({}, {'id':'section'},context,
                                       {'questions':[],'coverage':{}},[])
    assert request['paper_plan']==before['paper_plan']
    assert request['paper_plan_upstream']==before['paper_plan_upstream']
    request['paper_plan_upstream'][0]['text']='仅改变请求副本'
    assert context==before
