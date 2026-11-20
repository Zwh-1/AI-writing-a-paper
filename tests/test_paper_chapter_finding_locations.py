from copy import deepcopy
import pytest
from fastapi import HTTPException
from app.writing_agent.paper_pipeline import chapter_finding_locations


@pytest.mark.parametrize('nid',['section-id','','paragraph-id'])
def test_provided_chapter_identity_retains_finding_and_never_invents_paragraph(nid):
    original={'coverage_complete':True,'summary':'原摘要','findings':[{'node_id':nid,'severity':'blocker',
        'kind':'argument','message':'原问题','rationale':'原修订理由','evidence_ids':['actual-source']}]}
    before=deepcopy(original);result=chapter_finding_locations(original,'section-id',{'paragraph-id'})
    assert original==before and result['coverage_complete'] is True
    finding=result['findings'][0]
    assert finding['section_ids']==['section-id'] and finding['severity']=='blocker'
    assert finding['message']=='原问题' and finding['rationale']=='原修订理由' and finding['evidence_ids']==['actual-source']
    assert finding['node_id']==('' if nid=='section-id' else nid)
    if nid=='section-id':assert finding['location_resolution']['paragraph_location']=='not_provided'


def test_unprovided_identifier_remains_an_error_without_dropping_finding():
    original={'findings':[{'node_id':'other-section','message':'original','severity':'blocker'}]}
    before=deepcopy(original)
    with pytest.raises(HTTPException) as raised:chapter_finding_locations(original,'section-id',{'paragraph-id'})
    assert raised.value.detail['code']=='INVALID_FINDING' and original==before
