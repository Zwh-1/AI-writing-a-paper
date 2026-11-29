import json
import pytest
from test_workbench import client  # noqa: F401
from test_paper_writing import manuscript as base_manuscript,finish  # noqa: F401
from app import db,provider
from app.writing_agent import contracts
from app.writing_agent.common import state


@pytest.fixture
def manuscript(base_manuscript):
    # These tests exercise review transport and receipts, not code grounding.
    # Keep the production implementation-evidence preflight enabled.
    env=base_manuscript
    db.execute("UPDATE sections SET kind='body',title='第二章 论述' WHERE project_id=? AND kind='implementation'",(env['pid'],))
    for section in env['sections']:
        if section['kind']=='implementation':section.update(kind='body',title='第二章 论述')
    # The production review manifest carries the published chapter contract.
    # Seed one per fixture section so this transport regression exercises the
    # same provenance contract as a real project.
    for section in env['sections']:
        contracts.save_contract(env['pid'],section['id'],
            {'goal':f"验证{section['title']}的章节范围与依据。"},state(env['pid'])['revision'])
    return env


def inner(user):
    frame=json.loads(user)
    return json.loads(frame['messages'][0]['content']) if 'messages' in frame else frame


def envelope(value):
    return {'text':db.dumps({'agent_transport':True,'text':db.dumps(value),'tool_calls':[]}),
            'usage':{},'cost':.001,'remote_id':'coverage-fixture','request_hash':'fixture'}


def test_complete_candidates_are_cross_checked_with_all_actual_original_blocks(manuscript,monkeypatch):
    from app import paper_review_sources,paper_review_wire
    original=paper_review_sources.prepared_input_estimate;chapter_budgets=[]
    def measured(task,system,payload,manifest,cfg):
        expanded=paper_review_wire.expand(payload)
        if str(expanded.get('scope','')).startswith('连续原文单元') and expanded.get('passages'):
            expected={p['section_id'] for p in expanded['passages']}
            assert expected=={manifest.get('section_id')}
            assert manifest.get('contract_version_id') and manifest.get('contract_versions')
            chapter_budgets.append(manifest['section_id'])
        return original(task,system,payload,manifest,cfg)
    monkeypatch.setattr(paper_review_sources,'prepared_input_estimate',measured)
    _,out=finish(manuscript)
    assert len(set(chapter_budgets))==5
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
