"""Cross-paragraph citations require a bibliography actually sent this round."""
from copy import deepcopy
import pytest
from app import writing_flow, writing_revision_patch as patches
from app.writing_quality_protocols import REVISION


def test_patch_may_use_another_editable_paragraphs_supplied_reference():
    candidate={'paragraphs':[
        {'text':'First comparison.','reference_ids':['r1']},
        {'text':'Second comparison.','reference_ids':['r2']},
        {'text':'Unrelated protected prose.','reference_ids':['r3']}],
        'missing_materials':[]}
    context={'project':{},'section':{'id':'section'},
        'references':[{'id':rid} for rid in ('r1','r2','r3','unread')],
        'sources':[],'project_evidence':[],'knowledge_units':[],
        'facts':[],'document_readings':[]}
    before=deepcopy((candidate,context))
    issues=[{'paragraph_index':0},{'paragraph_index':1}]
    prior=patches.contract(candidate,issues)
    request=writing_flow._revision_patch_available_context(context,candidate,issues,1,prior)
    approved=request['revision_patch_contract']
    assert {row['id'] for row in request['references']}=={'r1','r2'}
    assert approved['paragraphs'][0]['allowed_reference_ids']==['r1','r2']
    assert prior['paragraphs'][0]['allowed_reference_ids']==['r1']
    target=approved['paragraphs'][0]
    def response(reference):
        return {'schema':REVISION,'candidate_hash':approved['candidate_hash'],
            'patches':[{'paragraph_id':target['paragraph_id'],'old_hash':target['old_hash'],
                'paragraph':{'text':'A source-bound comparison.','reference_ids':[reference]}}]}
    revised,receipt=patches.apply(candidate,response('r2'),approved)
    assert revised['paragraphs'][0]['reference_ids']==['r2']
    assert revised['paragraphs'][1:]==candidate['paragraphs'][1:]
    assert receipt['changed_paragraph_indices']==[0]
    for missing in ('r3','unread','invented'):
        with pytest.raises(ValueError,match='authorized reference inventory'):
            patches.apply(candidate,response(missing),approved)
    assert (candidate,context)==before


def test_empty_supplied_inventory_does_not_grant_new_citations():
    candidate={'paragraphs':[{'text':'Original sentence.'}]}
    issues=[{'paragraph_index':0}]
    approved=patches.contract(candidate,issues)
    request=writing_flow._revision_patch_available_context(
        {'section':{'id':'s'},'references':[{'id':'unlinked'}]},candidate,issues,1,approved)
    assert request['references']==[]
    assert request['revision_patch_contract']['paragraphs'][0]['allowed_reference_ids']==[]
