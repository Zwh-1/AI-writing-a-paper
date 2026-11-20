import json
import pytest
from test_workbench import client  # noqa: F401
from test_paper_writing import manuscript,finish  # noqa: F401
from app import db,provider


def inner(user):
    frame=json.loads(user)
    return json.loads(frame['messages'][0]['content']) if 'messages' in frame else frame


def envelope(value):
    return {'text':db.dumps({'agent_transport':True,'text':db.dumps(value),'tool_calls':[]}),
            'usage':{},'cost':.001,'remote_id':'coverage-fixture','request_hash':'fixture'}


def test_complete_candidates_are_cross_checked_with_all_actual_original_blocks(manuscript):
    _,out=finish(manuscript)
    review=out['whole_paper_review']
    actual=next(p for p in manuscript['review_calls'] if p.get('scope')=='全部当前候选原文的联合跨章核对')
    assert {p['section_id'] for p in actual['passages']}=={s['section_id'] for s in out['paper_sections']}
    assert actual['current_candidate_scope']['current_body_field']=='passages'
    assert not any('navigation_indexes' in p for p in manuscript['review_calls'])
    assert review['coverage_complete'] and len(review['chunks'])==5
    assert review['cross_passage_checks'][0]['scope']=='full_current_candidate'


@pytest.mark.parametrize('initial_coverage',['missing','false'])
def test_missing_declaration_requires_actual_receipts_without_discarding_findings(manuscript,monkeypatch,initial_coverage):
    original=provider.generate;followups=[];affected=[]
    def generate(system,user,images=None):
        payload=inner(user)
        if payload.get('coverage_requirement'):
            followups.append(payload)
            return envelope({'receipts':[{'node_id':p['node_id'],'read':True,'reason':'已核对本块及条件'} for p in payload['passages']],
                'coverage_complete':True,'summary':'完成实际补审',
                'findings':[{'kind':'argument','severity':'blocker','message':'补审实际发现'}]})
        if payload.get('scope','').startswith('连续原文单元') and not affected:
            affected.append(payload)
            value={'findings':[{'kind':'coherence','severity':'warning','message':'原审实际发现'}]}
            if initial_coverage=='false':value['coverage_complete']=False
            return envelope(value)
        return original(system,user,images)
    monkeypatch.setattr(provider,'generate',generate)
    _,out=finish(manuscript);review=out['whole_paper_review']
    original_finding=next(f for f in review['findings'] if f['message']=='原审实际发现')
    affected_sid=original_finding['section_ids'][0]
    record=next(row for row in review['chunks'] if row['section_id']==affected_sid)
    if initial_coverage=='missing':
        assert len(followups)==1 and followups[0]['passages']==affected[0]['passages']
        assert record['coverage_receipt']['declaration']=='not_reported'
        assert record['coverage_receipt']['followup']['receipts']
        assert review['coverage_complete'] and review['buckets']['hard_blocker'][0]['message']=='补审实际发现'
    else:
        assert not followups and record['coverage_receipt']['declaration']=='reported_false'
        assert not review['coverage_complete'] and review['unresolved_scopes']


def test_native_adapter_replays_all_disjoint_review_objects_without_changing_raw_output():
    from app.writing_agent.provider_adapter import finish_structured
    raw='{"findings":[]}\n{"coverage_complete":true,"summary":"实际声明"}'
    saved={'text':raw,'tool_calls':[]}
    result=finish_structured({}, {},'',{}, {'stage':'paper_chunk'},saved,{},None,None,None)
    assert saved['text']==raw
    assert json.loads(result['text'])=={'findings':[],'coverage_complete':True,'summary':'实际声明'}
