"""Distinct read receipts do not imply distinct source versions."""
from copy import deepcopy
import pytest
from fastapi import HTTPException
from app.writing_agent.paper_pipeline import merge_read_scopes,merge_candidate_provenance


def scope(receipt,start=0,end=10):
    return {'parse_id':'parse','scope':'question_bound_reading_range','passage_ids':['unit'],
        'reading_ranges':[{'unit_id':'unit','char_start':start,'char_end':end,'reading_id':receipt}]}


def test_same_text_read_for_two_chapters_retains_both_receipts():
    a=scope('chapter-one');b=scope('abstract');before=deepcopy((a,b))
    merged=merge_read_scopes(a,b)
    assert merged['reading_ranges']==[a['reading_ranges'][0],b['reading_ranges'][0]]
    assert merged['scope']=='disjoint_read_observations'
    assert merge_read_scopes(merged,b)==merged
    assert (a,b)==before


def test_disjoint_actual_passages_do_not_make_unread_gap_available():
    a=scope('a',0,10);b=scope('b',20,30)
    merged=merge_read_scopes(a,b)
    assert [(r['char_start'],r['char_end']) for r in merged['reading_ranges']]==[(0,10),(20,30)]
    assert not any(r['char_start']<=15<r['char_end'] for r in merged['reading_ranges'])


@pytest.mark.parametrize('change',['parse','scope','metadata','bounds','boolean','passage','receipt','missing'])
def test_incompatible_or_untraceable_read_scope_still_fails(change):
    a=scope('a');b=scope('b')
    if change=='parse':b['parse_id']='another-version'
    elif change=='scope':b['scope']='navigation_only'
    elif change=='metadata':b['content_hash']='changed'
    elif change=='bounds':b['reading_ranges'][0]['char_end']=0
    elif change=='boolean':b['reading_ranges'][0]['char_start']=False
    elif change=='passage':b['reading_ranges'][0]['unit_id']='unread'
    elif change=='receipt':b['reading_ranges'][0]['reading_id']=123
    else:b['reading_ranges']=[]
    with pytest.raises(ValueError):merge_read_scopes(a,b)


@pytest.mark.parametrize('field',['knowledge_unit_versions','document_reading_versions','fact_revisions','source_read_scopes'])
def test_content_version_conflicts_remain_atomic_hard_failures(field):
    previous={field:{'source':'old'},'knowledge_read_scopes':{'unit':scope('a')}}
    before=deepcopy(previous)
    with pytest.raises(HTTPException) as error:
        merge_candidate_provenance(previous,{field:{'source':'changed'},
            'knowledge_read_scopes':{'unit':scope('b')}})
    assert error.value.status_code==409 and previous==before


def test_compatible_observations_merge_without_rewriting_original_manifests():
    a={'knowledge_unit_versions':{'unit':'hash'},'knowledge_read_scopes':{'unit':scope('a')},
        'document_reading_versions':{'a':'a-hash'},'source_ids':['s1'],'file_ids':['file']}
    b={'knowledge_unit_versions':{'unit':'hash'},'knowledge_read_scopes':{'unit':scope('b')},
        'document_reading_versions':{'b':'b-hash'},'source_ids':['s2'],'file_ids':['file']}
    originals=deepcopy((a,b));merged=merge_candidate_provenance(a,b)
    assert set(merged['document_reading_versions'])=={'a','b'}
    assert merged['source_ids']==['s1','s2'] and merged['file_ids']==['file']
    assert len(merged['knowledge_read_scopes']['unit']['reading_ranges'])==2
    assert (a,b)==originals
