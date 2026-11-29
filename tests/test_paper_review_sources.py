import json
from copy import deepcopy
from app.paper_review_sources import batches


def test_large_originals_are_read_losslessly_in_bounded_batches():
    original=''.join(f'第{i}段原文及其条件。\n' for i in range(1000))
    payload={'passages':[{'node_id':'p','text':'完整正文'}], 'rules':['规则'],
        'evidence':[{'id':'s','kind':'literature','payload':{'text':original,'version':'v'}}]}
    saved=deepcopy(payload)
    fits=lambda value:len(json.dumps(value,ensure_ascii=False))<=1800
    result=batches(payload,fits)
    assert result and len(result)>1 and all(fits(row) for row in result)
    pieces=[item for row in result for item in row['evidence']]
    assert ''.join(item['payload']['text'] for item in pieces)==original
    assert all(row['passages']==payload['passages'] and row['rules']==payload['rules'] for row in result)
    assert payload==saved
    cursor=0
    for item in pieces:
        scope=item['payload']['review_original_range']
        assert scope['char_start']==cursor
        cursor=scope['char_end']
        assert item['payload']['text']==original[scope['char_start']:cursor]
    assert cursor==len(original)


def test_small_review_payload_is_not_changed():
    payload={'evidence':[{'id':'s','payload':{'text':'原文'}}],'passages':[{'text':'正文'}]}
    assert batches(payload,lambda value:True)==[payload]


def test_unbatchable_metadata_or_body_remains_unresolved():
    assert batches({'passages':['x'*3000],'evidence':[]},lambda v:len(str(v))<1000) is None
    assert batches({'evidence':[{'id':'s','payload':{'binary':'x'*3000}}]},lambda v:len(str(v))<1000) is None


def test_source_batches_restore_shared_code_text_before_separating_its_owner():
    from app.writing_agent.common import digest
    source='first\nsecond\n'
    originals=[{'id':'owner','payload':{'text':source,'line_start':10}},
        {'id':'ref','payload':{'line_start':11,'line_end':11,'exact_text_reference':{
            'evidence_id':'owner','line_start':11,'line_end':11,'text_hash':digest('second\n')}}},
        {'id':'large','payload':{'text':'段落。\n'*1000}}]
    result=batches({'evidence':originals,'passages':['正文']},lambda v:len(json.dumps(v,ensure_ascii=False))<1600)
    assert result
    observed=next(item for row in result for item in row['evidence'] if item['id']=='ref')
    assert observed['payload']['text']=='second\n'
    assert 'exact_text_reference' not in observed['payload']
    assert 'exact_text_reference' in originals[1]['payload']


def test_reuse_requires_every_original_source_batch_to_have_completed_receipt(monkeypatch):
    from app.writing_agent import paper_review_reuse as reuse
    from app import db
    states={'r1':'completed','r2':'completed'}
    def lookup(sql,args):
        identity=args[0]
        return {'project_id':'p','status':states[identity],
                'manifest':db.dumps({'stage':'paper_chunk','scope_id':'s'+identity[-1],'section_id':'chapter'})}
    monkeypatch.setattr(db,'one',lookup)
    record={'coverage_complete':True,'section_id':'chapter','scope_id':'all','node_ids':['n'],
        'coverage_receipt':{'declaration':'source_batches','source_batch_count':2,'batches':[
            {'scope_id':'s1','coverage_receipt':{'initial_run_id':'r1','declaration':'reported_true'}},
            {'scope_id':'s2','coverage_receipt':{'initial_run_id':'r2','declaration':'reported_true'}}]}}
    parsed={'coverage_complete':True,'summary':'checked','findings':[]}
    assert reuse.complete('p',record,parsed)
    states['r2']='outcome_unknown'
    assert not reuse.complete('p',record,parsed)
    states['r2']='completed'
    record['coverage_receipt']['batches'].pop()
    assert not reuse.complete('p',record,parsed)


def test_whole_chapter_planning_avoids_repeated_source_serialization():
    from app.paper_review_sources import passage_groups
    passages=[{'node_id':str(i)} for i in range(80)];calls=[]
    def possible(values):
        calls.append(len(values));return True
    assert passage_groups(passages,possible)==([passages],[])
    assert calls==[80]


def test_bounded_chapter_fallback_retains_overlap_and_unresolved_units():
    from app.paper_review_sources import passage_groups
    passages=[{'node_id':str(i)} for i in range(6)]
    def possible(values):return len(values)<=3 and all(p['node_id']!='4' for p in values)
    groups,unresolved=passage_groups(passages,possible)
    assert [[p['node_id'] for p in g] for g in groups]==[['0','1','2'],['2','3'],['5']]
    assert unresolved==[passages[4]]
    assert {p['node_id'] for g in groups for p in g}|{p['node_id'] for p in unresolved}=={str(i) for i in range(6)}


def test_reused_multi_source_scope_keeps_all_actual_request_ids():
    from app.writing_agent.paper_review_reuse import receipt_run_ids
    receipt={'declaration':'source_batches','batches':[
        {'coverage_receipt':{'initial_run_id':'r1','declaration':'reported_true',
            'severity_repair':{'run_id':'repair'}}},
        {'coverage_receipt':{'initial_run_id':'r2','declaration':'not_reported',
            'followup':{'run_id':'coverage'}}}]}
    assert receipt_run_ids(receipt)==['r1','repair','r2','coverage']


def test_review_budget_measures_enriched_transport_frame(monkeypatch):
    from app import paper_review_sources,token_measurement,prompt_layout,db
    from app.writing_agent import provider_adapter,packing
    monkeypatch.setattr(provider_adapter,'prepare_system',lambda task,system,payload,manifest:(system+' guidance',{**manifest,'bound':True}))
    monkeypatch.setattr(prompt_layout,'version',lambda task:'cache_v2')
    def frame(payload,manifest,system,cfg):
        assert manifest['bound'] and manifest['prompt_layout_version']=='cache_v2'
        return system+' aliases layout',{'messages':[{'role':'user','content':'actual-layout'}],'tools':[]}
    monkeypatch.setattr(packing,'frame',frame)
    def measure(system,user,cfg):
        assert system=='review guidance aliases layout'
        assert db.loads(user)['messages'][0]['content']=='actual-layout'
        assert cfg['agent_transport'] is True
        return 999
    monkeypatch.setattr(token_measurement,'input_estimate',measure)
    assert paper_review_sources.prepared_input_estimate({},'review',{}, {'stage':'paper_chunk'},{})==999


def test_review_budget_includes_the_same_frozen_collaboration_as_final_gateway(monkeypatch):
    from app import paper_review_sources,token_measurement,prompt_layout,agent_collaboration,task_agents
    from app.writing_agent import provider_adapter,packing
    monkeypatch.setattr(provider_adapter,'prepare_system',lambda t,s,p,m:(s,m))
    monkeypatch.setattr(prompt_layout,'version',lambda t:'cache_v2')
    monkeypatch.setattr(packing,'frame',lambda p,m,s,c:(s,{'messages':[]}))
    monkeypatch.setattr(agent_collaboration,'deliver_snapshot',lambda t,s,i:s+' immutable-analysis:'+i)
    seen=[]
    monkeypatch.setattr(token_measurement,'input_estimate',lambda s,u,cfg:seen.append(s) or len(s))
    manifest={'prepared_collaboration_receipt_id':'frozen'}
    n=paper_review_sources.prepared_input_estimate({},'rules and originals',{},manifest,{})
    wire,meta=task_agents.shared_context({},manifest,'rules and originals','changed-hash')
    assert seen==[wire] and n==len(wire)
    assert meta['agent_collaboration_receipt_id']=='frozen'
