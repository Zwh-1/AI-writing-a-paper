import pytest
from app.writing_agent.review_response import parse,validate_receipts


def test_disjoint_review_objects_preserve_declared_coverage_and_findings():
    text='```json\n{"findings":[{"severity":"blocker","message":"保留原问题"}]}\n{"coverage_complete":true,"summary":"实际核对"}\n```'
    result=parse(text)
    assert result=={'findings':[{'severity':'blocker','message':'保留原问题'}],
                    'coverage_complete':True,'summary':'实际核对'}


@pytest.mark.parametrize('text',[
    '{"findings":[]} {"findings":[],"coverage_complete":true}',
    '{"findings":[]} {"coverage_complete":true',
    '{"findings":[]} trailing prose',
    '{"findings":[]} {"action":"done"}',
    '{"coverage_complete":true,"coverage_complete":false}',
    '{"coverage_complete":"true"}',
])
def test_review_parser_rejects_silent_data_loss(text):
    with pytest.raises(ValueError):parse(text)


def test_missing_and_explicit_false_coverage_are_distinct():
    assert 'coverage_complete' not in parse('{"findings":[]}')
    assert parse('{"findings":[],"coverage_complete":false}')['coverage_complete'] is False


def response(receipts,complete=True):
    return {'receipts':receipts,'findings':[{'severity':'blocker','kind':'argument','message':'原发现'}],
            'coverage_complete':complete,'summary':'实际补审，不是人工通过'}


def test_receipts_need_every_expected_block_once_and_preserve_findings():
    result=validate_receipts(response([{'node_id':'p1','read':True,'reason':'已核对条件'}]),{'p1'})
    assert result['findings'][0]['severity']=='blocker' and result['coverage_complete']


@pytest.mark.parametrize('receipts',[
    [{'node_id':'p2','read':True,'reason':'读过'}],
    [{'node_id':'p1','read':True,'reason':'读过'},{'node_id':'p1','read':True,'reason':'重复'}],
    [{'node_id':'p1','read':False,'reason':'无法核对'}],
    [{'node_id':'p1','read':'true','reason':'类型错误'}],
])
def test_invalid_or_unread_receipts_cannot_certify_coverage(receipts):
    with pytest.raises(ValueError):validate_receipts(response(receipts),{'p1'})


def test_actual_unread_receipt_keeps_incomplete_scope():
    result=validate_receipts(response([{'node_id':'p1','read':False,'reason':'缺少可读正文'}],False),{'p1'})
    assert result['coverage_complete'] is False


def test_explicit_suggested_revision_is_preserved_without_altering_verdict_or_receipts():
    value=response([{'node_id':'p1','read':True,'reason':'已逐块核对'}])
    value['findings'][0].update(rationale='原核对理由',suggested_revision='保留原字段的具体修订建议')
    result=validate_receipts(value,{'p1'})
    assert result['coverage_complete'] is True and result['receipts']==value['receipts']
    assert result['findings'][0]['severity']=='blocker'
    assert result['findings'][0]['rationale']=='原核对理由'
    assert result['findings'][0]['suggested_revision']=='保留原字段的具体修订建议'


def test_unknown_finding_extensions_still_fail_closed():
    value=response([{'node_id':'p1','read':True,'reason':'已核对'}])
    value['findings'][0]['silently_change_verdict']=True
    with pytest.raises(ValueError):validate_receipts(value,{'p1'})


def test_identical_empty_sentence_location_keeps_all_judgments_and_declaration():
    text='{"findings":[{"node_id":"p1","sentence_id":"","severity":"blocker","kind":"argument","message":"原问题","sentence_id":""}],"coverage_complete":false,"summary":"仍有未核对范围"}'
    result=parse(text)
    assert result['coverage_complete'] is False
    assert result['findings'][0]=={'node_id':'p1','sentence_id':'','severity':'blocker','kind':'argument','message':'原问题'}


@pytest.mark.parametrize('text',[
    '{"findings":[{"sentence_id":"","sentence_id":"actual"}]}',
    '{"findings":[{"severity":"blocker","severity":"warning"}]}',
    '{"coverage_complete":true,"coverage_complete":true}',
])
def test_empty_location_normalization_never_chooses_conflicting_or_coverage_fields(text):
    with pytest.raises(ValueError):parse(text)


def test_large_cross_receipt_brevity_does_not_change_paid_leaf_prompt():
    from app.writing_agent.review_response import COVERAGE_NOTE,coverage_note
    assert coverage_note('paper_chunk',27)==COVERAGE_NOTE
    assert coverage_note('paper_chunk',20)==COVERAGE_NOTE
    assert coverage_note('paper_cross_passages',12)==COVERAGE_NOTE
    assert '8至15' in coverage_note('paper_cross_passages',115)
    assert '不得合并或省略' in coverage_note('paper_cross_passages',115)


def test_null_optional_finding_locations_keep_verdict_and_do_not_request_repair():
    from copy import deepcopy
    from app.writing_agent.review_response import verification_with_severity_repair
    value={'findings':[{'node_id':None,'sentence_id':None,'severity':'blocker','kind':'argument',
            'message':'章节整体仍有实质矛盾','evidence_ids':['original']}],
           'coverage_complete':False,'summary':'范围尚未读完'}
    before=deepcopy(value)
    def repair(_):raise AssertionError('Optional empty locations require no paid repair')
    parsed,receipt=verification_with_severity_repair(value,repair)
    assert value==before and receipt is None
    finding=parsed['findings'][0]
    assert finding['node_id']==finding['sentence_id']==''
    assert finding['severity']=='blocker' and finding['message']==before['findings'][0]['message']
    assert finding['evidence_ids']==['original'] and parsed['coverage_complete'] is False


@pytest.mark.parametrize('location',[4,[],{}])
def test_non_string_optional_finding_locations_are_still_rejected(location):
    value=response([{'node_id':'p1','read':True,'reason':'实际核对'}])
    value['findings'][0]['node_id']=location
    with pytest.raises(ValueError):validate_receipts(value,{'p1'})


def test_null_required_receipt_identity_does_not_gain_coverage():
    value=response([{'node_id':None,'read':True,'reason':'没有合法实际位置'}])
    value['findings'][0].update(node_id=None,sentence_id=None)
    with pytest.raises(ValueError):validate_receipts(value,{'p1'})


def test_null_optional_locations_do_not_relax_unread_receipts():
    value=response([{'node_id':'p1','read':False,'reason':'仍未读取'}])
    value['findings'][0].update(node_id=None,sentence_id=None)
    with pytest.raises(ValueError):validate_receipts(value,{'p1'})
