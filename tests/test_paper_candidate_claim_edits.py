from copy import deepcopy
import pytest
from fastapi import HTTPException
from app.paper_candidate_claim_edits import correction
from app.writing_evidence_quality import text_hash


def original():
    text='前言。版本唯一性只约束VERSION。后句。'
    claims=[]
    for identity,quote in [('c1','版本唯一性只约束VERSION。'),('c2','后句。')]:
        start=text.index(quote);claims.append({'local_id':identity,'text':quote,'text_hash':text_hash(quote),
            'start_cp':start,'end_cp':start+len(quote),'rendered_start_cp':start,'rendered_end_cp':start+len(quote),
            'support':'supports','source_records':[{'id':'immutable-source','version':'frozen-version'}],'evidence_ids':['original']})
    return {'type':'paragraph','attrs':{'nodeId':'p','evidenceIds':['original'],'claimEvidence':claims},'content':[{'type':'text','text':text}]}


def selection(node):
    return [{'node_id':'p','local_id':'c1','previous_text_hash':node['attrs']['claimEvidence'][0]['text_hash'],
             'text':'非空组合键受到联合唯一约束；记录类别的填值规则另由业务校验。'}]


def test_explicit_claim_correction_preserves_original_sources_and_relocates_following_claim():
    node=original();before=deepcopy(node);updated=correction(node,selection(node))
    assert node==before and updated['attrs']['evidenceIds']==before['attrs']['evidenceIds']
    for old,new in zip(before['attrs']['claimEvidence'],updated['attrs']['claimEvidence']):
        assert new['source_records']==old['source_records'] and new['evidence_ids']==old['evidence_ids']
        assert updated['content'][0]['text'][new['start_cp']:new['end_cp']]==new['text']
        assert text_hash(new['text'])==new['text_hash']
    assert updated['attrs']['claimEvidence'][0]['support']=='not_checked'
    assert updated['attrs']['claimEvidence'][1]['support']=='supports'


@pytest.mark.parametrize('mode',['hash','span','overlap','duplicate','split_text','rendered_offset'])
def test_ambiguous_or_unmatched_source_spans_are_rejected(mode):
    node=original();edits=selection(node)
    if mode=='hash':edits[0]['previous_text_hash']='wrong'
    elif mode=='span':node['attrs']['claimEvidence'][0]['start_cp']+=1
    elif mode=='overlap':node['attrs']['claimEvidence'][1]['start_cp']=1
    elif mode=='duplicate':edits.append(deepcopy(edits[0]))
    elif mode=='split_text':
        full=node['content'][0]['text'];node['content'][0]['text']=full[:1]
        node['content'].append({'type':'text','text':full[1:]})
    else:node['attrs']['claimEvidence'][0]['rendered_start_cp']+=1
    before=deepcopy(node)
    with pytest.raises(HTTPException):correction(node,edits)
    assert node==before
