from copy import deepcopy
import pytest
from fastapi import HTTPException
from app.paper_candidate_claim_edits import correction
from app.writing_evidence_quality import text_hash


def sample():
    before='原有导语。尚未读取某功能，因此不能判定其实现状态。后续验证。'
    span='尚未读取某功能，因此不能判定其实现状态。'
    node={'type':'paragraph','attrs':{'nodeId':'p','claimEvidence':[{
        'local_id':'c','text':span,'text_hash':text_hash(span),'start_cp':5,'end_cp':5+len(span),
        'role':'inference','support':'not_checked','evidence_ids':[],'source_records':[]}]},
        'content':[{'type':'text','text':before}]}
    request={'node_id':'p','local_id':'c','previous_text_hash':text_hash(span),
        'previous_paragraph_hash':text_hash(before),'rewrite_unbound_inference':True,
        'paragraph_text':'该限制属于测试验证范围；源码读取进度不作为功能缺失的证据。'}
    return node,request


def test_reannotates_only_explicit_unbound_inference_and_grants_no_support():
    node,request=sample();before=deepcopy(node);result=correction(node,[request]);claim=result['attrs']['claimEvidence'][0]
    assert node==before and result['content'][0]['text']==request['paragraph_text']
    assert claim['start_cp']==0 and claim['end_cp']==len(claim['text'])
    assert claim['text_hash']==text_hash(claim['text']) and claim['support']=='not_checked'


@pytest.mark.parametrize('change',[{'source_records':[{'id':'actual-source'}]}, {'support':'supported'}, {'human_approval':True}])
def test_cannot_reflow_source_bound_or_approved_claim(change):
    node,request=sample();node['attrs']['claimEvidence'][0].update(change)
    with pytest.raises(HTTPException):correction(node,[request])


def test_reflow_requires_exact_current_paragraph_version():
    node,request=sample();request['previous_paragraph_hash']='stale'
    with pytest.raises(HTTPException):correction(node,[request])
