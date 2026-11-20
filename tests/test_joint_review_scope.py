from copy import deepcopy
from app.writing_agent.joint_review_scope import select


def arguments():
    return ({'rules':[{'id':'r','modality':'mandatory'}]},
        [{'node_id':'p1','text':'全部原文甲'},{'node_id':'p2','text':'全部原文乙'}],
        [{'section_id':'s','content':{'goal':'原合同'}}],
        [{'id':'e','payload':{'text':'来源全部原文'}}],{'status':'complete_unadopted_candidate'})


def test_joint_keeps_all_originals_when_the_entire_input_fits():
    args=arguments();before=deepcopy(args)
    result=select(*args,lambda _:True)
    assert result['passages']==args[1] and result['evidence']==args[3]
    assert 'source_scope' not in result and args==before


def test_limited_joint_keeps_every_body_block_and_limits_the_actual_question():
    args=arguments();before=deepcopy(args);calls=[]
    def fits(payload):calls.append(payload);return not payload['evidence']
    result=select(*args,fits)
    assert len(calls)==2 and result['passages']==args[1]
    assert result['contracts']==args[2] and result['rules']==args[0]['rules']
    assert result['source_scope']['mode']=='internal_consistency_complete_body'
    assert result['source_scope']['joint_checks_external_factual_support'] is False
    assert result['source_scope']['joint_certifies_all_claims'] is False
    assert result['response_contract']['required_keys']==['findings','coverage_complete','summary']
    assert 'false' in result['response_contract']['coverage_complete']
    assert '原始证据' in result['question'] and args==before


def test_even_body_too_large_does_not_drop_blocks_or_pretend_complete():
    args=arguments();before=deepcopy(args)
    assert select(*args,lambda _:False) is None
    assert args==before
