from copy import deepcopy
import json
import pytest
from app.paper_review_wire import compact, expand, FIELD, REF, RECORD


def payload():
    locator = {'page': 7, 'recognition': [{'text': '实际原文与否定条件', 'box': [1, 2, 30, 40]}] * 120}
    return {'rules': [{'id': 'r1', 'modality': 'mandatory', 'conditions': {'unless': '不适用时不得扩大'}}],
            'passages': [{'node_id': 'p1', 'text': '没有执行记录，不能宣称通过。'}],
            'evidence': [{'id': 'e1', 'payload': {'text': '原文甲', 'locator': locator,
                           'read_observations': [{'locator': deepcopy(locator), 'range_start': 10, 'range_end': 22}]}}]}


def test_repeated_ocr_locations_round_trip_without_changing_identity_scope_or_prose():
    original = payload()
    before = deepcopy(original)
    wire = compact(original)
    assert original == before
    assert FIELD in wire
    assert len(json.dumps(wire, ensure_ascii=False)) < len(json.dumps(original, ensure_ascii=False))
    assert expand(wire) == original
    # The actual prepared HTTP serializer may sort every object key.
    assert expand(json.loads(json.dumps(wire, sort_keys=True))) == original


def test_literal_reference_shaped_source_data_remains_literal():
    original = payload()
    original['literal'] = {REF: 0}
    original['record_literal'] = {RECORD: [0, '原始标记']}
    original['escape_literal'] = {RECORD: ['literal', {'a': 1}]}
    assert expand(compact(original)) == original


def test_caller_metadata_is_not_overwritten():
    original = payload()
    original[FIELD] = {'caller_data': True}
    assert compact(original) == original


@pytest.mark.parametrize('mutation', ['index', 'hash', 'value', 'location', 'prose'])
def test_reference_and_original_input_tampering_fail_closed(mutation):
    wire = compact(payload())
    path = next(iter(wire[FIELD]['references']))
    if mutation == 'index':
        wire[FIELD]['references'][path] = -1
    elif mutation == 'hash':
        wire[FIELD]['values'][0]['sha256'] = '0' * 64
    elif mutation == 'value':
        wire[FIELD]['values'][0]['value']['page'] = 8
    elif mutation == 'location':
        wire[FIELD]['references']['/missing'] = 0
    else:
        wire['passages'][0]['text'] = '测试全部通过。'
    with pytest.raises(ValueError):
        expand(wire)


def test_small_unique_input_stays_literal():
    original = {'passages': [{'node_id': 'p1', 'text': '原文'}]}
    assert compact(original) == original and expand(original) == original


def test_distinct_ocr_box_coordinates_and_text_remain_exact():
    original = payload()
    original['ocr'] = [{'text': str(i), 'box': {'x': i + .1, 'y': i + .2, 'width': 10., 'height': 15.}} for i in range(200)]
    wire = compact(original)
    assert wire[FIELD]['record_fields']
    assert expand(wire) == original
    broken = deepcopy(wire)
    broken[FIELD]['record_fields'][0][0] = 'changed-coordinate-name'
    with pytest.raises(ValueError):
        expand(broken)


def test_returned_oversized_navigation_gets_one_explicit_contract_repair():
    from app.writing_agent.paper_pipeline import navigation_result
    nodes = ['n' + str(i) for i in range(21)]
    original = {'requests': [{'node_ids': nodes, 'question': '核对具体关系'}],
                'findings': [], 'coverage_complete': False, 'summary': '范围尚需核验'}
    fixed = {**original, 'requests': [{'node_ids': nodes[:12], 'question': '核对第一组关系'},
                                    {'node_ids': nodes[12:], 'question': '核对第二组关系'}]}
    calls = []
    def fake(system, request, stage, extra):
        calls.append((request, stage, extra))
        return original if len(calls) == 1 else fixed
    result = navigation_result(fake, {'navigation_indexes': ['actual-index']})
    assert len(calls) == 2
    assert calls[1][0]['format_repair']['returned_result'] == original
    assert calls[1][2] == {'format_attempt': 1}
    assert {n for r in result['requests'] for n in r['node_ids']} == set(nodes)
    assert result['coverage_complete'] is False


def test_navigation_transport_failure_does_not_trigger_format_repair():
    from app.writing_agent.paper_pipeline import navigation_result
    calls = []
    def failed(*args):
        calls.append(args)
        raise RuntimeError('Remote execution outcome is unknown')
    with pytest.raises(RuntimeError):
        navigation_result(failed, {})
    assert len(calls) == 1
