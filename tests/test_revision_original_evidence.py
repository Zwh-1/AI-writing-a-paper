import pytest
from fastapi import HTTPException
from app import paper_writing
from app.writing_agent import evidence


def test_revision_original_code_pins_preserve_ids_and_require_current_snapshot(monkeypatch):
    monkeypatch.setattr(evidence,'get',lambda pid,eid,remote=False:{'version_current':True,'validity':'current',
                'origin_type':'code','origin_id':'snapshot','id':eid})
    assert paper_writing.revision_evidence_inputs('p','snapshot',{'section'},{'section':['a','a','b']}) == {'section':['a','b']}
    with pytest.raises(HTTPException):
        paper_writing.revision_evidence_inputs('p','other-snapshot',{'section'},{'section':['a']})


@pytest.mark.parametrize('value',[{'outside':['a']},{'section':'a'},{'section':['']},[]])
def test_invalid_original_pin_scope_is_rejected(value):
    with pytest.raises(HTTPException):
        paper_writing.revision_evidence_inputs('p','snapshot',{'section'},value)
