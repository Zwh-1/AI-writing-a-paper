from copy import deepcopy
import pytest
from pydantic import ValidationError
from app.writing_agent.review_response import PaperVerification,CoverageResponse,parse,verification_with_severity_repair,validate_receipts


@pytest.mark.parametrize('field',['findings_note','coverage_complete_note','note'])
def test_auxiliary_findings_note_preserves_original_verdict_and_summary_without_paid_repair(field):
    value={'findings':[{'severity':'blocker','kind':'argument','message':'原始判断'}],
           'coverage_complete':False,'summary':'原始摘要',field:'仅本批实际来源，未证明测试通过'}
    before=deepcopy(value)
    def paid_repair(_):raise AssertionError('Returned commentary needs no model call')
    parsed,repair=verification_with_severity_repair(value,paid_repair)
    assert value==before and repair is None
    assert parsed[field]==value[field] and parsed['summary']==value['summary']
    assert parsed['findings'][0]['severity']=='blocker' and parsed['coverage_complete'] is False


def test_auxiliary_commentary_does_not_change_requested_response_schema_or_default_result():
    for model in (PaperVerification,CoverageResponse):
        assert not {'findings_note','coverage_complete_note','note'} & model.model_json_schema()['properties'].keys()
    assert 'findings_note' not in PaperVerification.model_validate({'findings':[]}).model_dump(exclude_none=True)


@pytest.mark.parametrize('field',['findings_note','coverage_complete_note','note'])
@pytest.mark.parametrize('note',[123,False,{},[]])
def test_auxiliary_note_rejects_nontext_without_disabling_extra_field_checks(field,note):
    with pytest.raises(ValidationError):PaperVerification.model_validate({field:note})
    with pytest.raises(ValidationError):PaperVerification.model_validate({'coverage_override':True})


def test_returned_note_is_lossless_in_disjoint_json_objects_and_coverage_receipts():
    assert parse('{"findings":[]} {"findings_note":"来源范围限制"}')['findings_note']=='来源范围限制'
    value={'findings':[],'findings_note':'未读范围仍须保留','coverage_complete':True,'summary':'原摘要',
           'receipts':[{'node_id':'p','read':False,'reason':'无法核对'}]}
    with pytest.raises(ValueError):validate_receipts(value,{'p'})
    value['coverage_complete']=False
    assert validate_receipts(value,{'p'})['findings_note']==value['findings_note']


@pytest.mark.parametrize('note',[None,'逐块核对完成；不证明运行结果'])
def test_coverage_note_preserves_required_receipts_and_never_overrides_unread_blocks(note):
    value={'findings':[],'coverage_complete':False,'coverage_complete_note':note,'summary':'仅本范围',
           'receipts':[{'node_id':'p','read':False,'reason':'来源不足'}]}
    before=deepcopy(value)
    parsed=validate_receipts(value,{'p'})
    assert value==before and parsed['coverage_complete'] is False and parsed['receipts']==value['receipts']
    if note is not None:assert parsed['coverage_complete_note']==note
    value['coverage_complete']=True
    with pytest.raises(ValueError):validate_receipts(value,{'p'})
    value['coverage_complete']=False;value['receipts'][0]['node_id']='other'
    with pytest.raises(ValueError):validate_receipts(value,{'p'})


def test_coverage_note_disjoint_json_merge_is_lossless_but_duplicate_keys_are_rejected():
    assert parse('{"findings":[]} {"coverage_complete_note":null}')['coverage_complete_note'] is None
    with pytest.raises(ValueError,match='重复'):
        parse('{"coverage_complete_note":null} {"coverage_complete_note":"不能择一"}')
