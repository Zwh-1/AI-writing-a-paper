from copy import deepcopy
import pytest
from pydantic import ValidationError
from app import provider
from app.writing_agent.review_response import verification_with_severity_repair,coverage_with_severity_repair


def review():
    return {'findings':[
        {'severity':'blocker','kind':'argument','message':'保留原硬阻塞','evidence_ids':['e1']},
        {'severity':'coherence','kind':'coherence','message':'原始发现，不得重写','evidence_ids':['e2']}],
        'coverage_complete':False,'summary':'原覆盖范围仍有缺口'}


def test_model_enum_repair_preserves_all_findings_and_incomplete_coverage():
    value=review();before=deepcopy(value);seen=[]
    def repair(request):
        seen.append(request)
        return {'severities':[{'finding_index':1,'severity':'warning','reason':'明确分类，未核销其他问题'}]},'repair-run'
    parsed,receipt=verification_with_severity_repair(value,repair)
    assert value==before and len(seen)==1
    assert seen[0]['invalid_findings']==[{'finding_index':1,'finding':before['findings'][1]}]
    assert len(parsed['findings'])==2 and parsed['findings'][0]['severity']=='blocker'
    assert parsed['findings'][1]['message']==before['findings'][1]['message']
    assert parsed['findings'][1]['evidence_ids']==['e2']
    assert parsed['coverage_complete'] is False and parsed['summary']==before['summary']
    assert receipt['run_id']=='repair-run' and receipt['human_approval'] is False


def test_valid_review_does_not_send_format_request():
    value=review();value['findings'][1]['severity']='warning'
    def repair(_):raise AssertionError('Valid review must not incur another call')
    parsed,receipt=verification_with_severity_repair(value,repair)
    assert receipt is None and parsed['coverage_complete'] is False


def test_non_severity_contract_errors_are_not_silently_repaired():
    value=review();value['findings'][0]['message']=''
    def repair(_):raise AssertionError('Different validation failure must fail closed')
    with pytest.raises(ValidationError):verification_with_severity_repair(value,repair)


@pytest.mark.parametrize('rows',[
    [{'finding_index':0,'severity':'info','reason':'不能改已有合法硬阻塞'}],
    [{'finding_index':1,'severity':'warning','reason':'第一项'}, {'finding_index':1,'severity':'info','reason':'重复索引'}],
    [{'finding_index':1,'severity':'warning','reason':'原文必须保留','message':'替换原文'}],
])
def test_repair_cannot_change_other_verdicts_duplicate_or_rewrite_findings(rows):
    with pytest.raises((ValueError,ValidationError)):
        verification_with_severity_repair(review(),lambda _:({'severities':rows},'bad-run'))


def test_unknown_repair_send_is_propagated_without_automatic_retry():
    calls=[]
    def repair(_):
        calls.append(True)
        raise provider.ProviderError('远端结果未知',unknown=True)
    with pytest.raises(provider.ProviderError) as error:
        verification_with_severity_repair(review(),repair)
    assert error.value.unknown and calls==[True]


def coverage_review():
    return {**review(),'receipts':[{'node_id':'p','read':False,'reason':'缺少来源，保留未读'}],
            'coverage_complete_note':'保留实际范围，不认证运行效果'}


def test_coverage_enum_repair_preserves_all_receipts_and_incomplete_coverage():
    value=coverage_review();before=deepcopy(value);calls=[]
    def repair(request):
        calls.append(request)
        return {'severities':[{'finding_index':1,'severity':'warning','reason':'按原发现分类'}]},'coverage-repair'
    parsed,receipt=coverage_with_severity_repair(value,{'p'},repair)
    assert value==before and len(calls)==1 and parsed['receipts']==before['receipts']
    assert parsed['coverage_complete'] is False and parsed['coverage_complete_note']==before['coverage_complete_note']
    assert parsed['findings'][0]['severity']=='blocker' and parsed['findings'][1]['message']==before['findings'][1]['message']
    assert receipt['run_id']=='coverage-repair' and receipt['human_approval'] is False


@pytest.mark.parametrize('fault',['unread_true','wrong_id','duplicate','bad_read','empty_message'])
def test_bad_coverage_contract_never_sends_paid_severity_classification(fault):
    value=coverage_review()
    if fault=='unread_true':value['coverage_complete']=True
    elif fault=='wrong_id':value['receipts'][0]['node_id']='other'
    elif fault=='duplicate':value['receipts'].append(deepcopy(value['receipts'][0]))
    elif fault=='bad_read':value['receipts'][0]['read']='true'
    else:value['findings'][0]['message']=''
    def repair(_):raise AssertionError('Invalid coverage must fail before a paid format repair')
    with pytest.raises((ValueError,ValidationError)):coverage_with_severity_repair(value,{'p'},repair)
