from app.writing_evidence_quality import normalize_candidate_links, candidate_links_problem


def test_only_evidence_in_actual_context_can_move_out_of_source_namespace():
    original={'paragraphs':[{'text':'按实际提供的证据解释实现。','source_ids':['source-1','evidence-1','unknown-1'],
        'claim_spans':[{'text':'具体主张','source_ids':['evidence-1']}]}]}
    context={'sources':[{'id':'source-1'}],'project_evidence':[{'id':'evidence-1'}]}
    normalized,changes=normalize_candidate_links(original,context)
    p=normalized['paragraphs'][0]
    assert p['source_ids']==['source-1','unknown-1'] and p['evidence_ids']==['evidence-1']
    assert p['claim_spans'][0]['evidence_ids']==['evidence-1']
    assert len(changes)==2 and all(x['to']=='evidence_ids' for x in changes)
    assert original['paragraphs'][0]['source_ids']==['source-1','evidence-1','unknown-1']
    assert 'unknown-1' in candidate_links_problem(normalized,context)


def test_real_but_unsupplied_evidence_and_existing_source_ids_are_not_reclassified():
    candidate={'paragraphs':[{'text':'有范围限制的主张。','source_ids':['both','not-in-context']}]}
    context={'sources':[{'id':'both'}],'project_evidence':[{'id':'both'}]}
    normalized,changes=normalize_candidate_links(candidate,context)
    assert normalized==candidate and changes==[]
    assert 'not-in-context' in candidate_links_problem(normalized,context)


def test_supplied_unit_and_evidence_keep_their_distinct_checks():
    candidate={'paragraphs':[{'text':'原文与项目观察共同支持。','source_ids':['unit-1','evidence-1']}]}
    context={'knowledge_units':[{'unit_id':'unit-1'}],'project_evidence':[{'id':'evidence-1'}]}
    normalized,changes=normalize_candidate_links(candidate,context)
    assert normalized['paragraphs'][0]['knowledge_unit_ids']==['unit-1']
    assert normalized['paragraphs'][0]['evidence_ids']==['evidence-1']
    assert not candidate_links_problem(normalized,context)


def test_references_are_checked_at_paragraph_and_citation_intent_before_review():
    context={'references':[{'id':'provided'}]}
    valid={'paragraphs':[{'text':'原文范围内的解释。','reference_ids':['provided'],
                         'citation_intents':[{'claim_id':'c1','reference_id':'provided'}]}]}
    assert not candidate_links_problem(valid,context)
    for paragraph in [
        {'text':'缺少书目。','reference_ids':['unprovided']},
        {'text':'缺少书目。','citation_intents':[{'claim_id':'c1','reference_id':'unprovided'}]},
    ]:
        assert 'unprovided' in candidate_links_problem({'paragraphs':[paragraph]},context)


def test_only_supplied_visual_plan_moves_out_of_asset_namespace():
    from app.chapter_visual_plans import candidate_problem
    context={'available_visuals':[{'id':'asset'}], 'chapter_materials':{
        'visual_plans':[{'id':'plan','evidence_ids':['code']} ]},
        'project_evidence':[{'id':'code'}]}
    original={'paragraphs':[{'text':'解释这个计划的具体流程。','visual_ids':['plan'], 'evidence_ids':['code']}]}
    normalized,changes=normalize_candidate_links(original,context)
    assert normalized['paragraphs'][0]['visual_ids']==[]
    assert normalized['paragraphs'][0]['visual_plan_ids']==['plan']
    assert changes[0]['to']=='visual_plan_ids' and original['paragraphs'][0]['visual_ids']==['plan']
    assert not candidate_links_problem(normalized,context)
    assert not candidate_problem(normalized,context)
    normalized['paragraphs'][0]['evidence_ids']=[]
    assert candidate_problem(normalized,context)  # A plan never replaces its source evidence.
    unknown={'paragraphs':[{'text':'错误编号。','visual_ids':['invented-plan']}]}
    unchanged,changes=normalize_candidate_links(unknown,context)
    assert unchanged==unknown and changes==[]
    assert 'invented-plan' in candidate_links_problem(unchanged,context)
    collision={'paragraphs':[{'text':'已提供图表。','visual_ids':['asset']}]}
    context['chapter_materials']['visual_plans'].append({'id':'asset','evidence_ids':['code']})
    assert normalize_candidate_links(collision,context)==(collision,[])
