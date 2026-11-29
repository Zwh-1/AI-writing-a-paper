"""Event-driven checks for rolling review scheduling; no paid transport."""
from copy import deepcopy
import threading
import pytest
from test_workbench import client  # noqa: F401
from test_ai_runtime import live_task  # noqa: F401
from test_paper_writing import finish  # noqa: F401
from test_paper_review_coverage import manuscript, base_manuscript  # noqa: F401
from test_paper_review_parallel import review_case
from app import db,documents,provider
from app.ai_runtime import parallel,policy
from app.writing_agent import paper_pipeline,provider_adapter


def test_fast_chapter_continues_before_slow_chapter_finishes(manuscript,monkeypatch):
    task,body,sections=review_case(manuscript)
    sections=deepcopy(sections)
    for section in sections:
        section['document']={'type':'doc','content':[
            documents.text_document('本章原文'+str(i))['content'][0] for i in range(3)]}
    from app import paper_review_sources,paper_review_wire
    def budget(task,system,payload,manifest,cfg):
        return 1 if len(paper_review_wire.expand(payload).get('passages',[]))<=2 else cfg['context_limit']
    monkeypatch.setattr(paper_review_sources,'prepared_input_estimate',budget)
    slow,fast=sections[0]['section_id'],sections[1]['section_id']
    slow_started=threading.Event();fast_second=threading.Event();seen={}
    original=provider_adapter.call
    def call(owner,profile,system,payload,manifest,*args,**kwargs):
        if manifest['stage']=='paper_chunk':
            sid=manifest['section_id'];index=manifest['paper_chunk_index']
            seen.setdefault(sid,[]).append(index)
            if sid==slow and index==0:
                slow_started.set()
                assert fast_second.wait(10),'A global review wave blocked the fast chapter successor'
            if sid==fast and index==1:
                assert slow_started.is_set()
                fast_second.set()
        return original(owner,profile,system,payload,manifest,*args,**kwargs)
    monkeypatch.setattr(provider_adapter,'call',call)
    result=paper_pipeline.review(task,body,sections)
    assert result['coverage_complete'] and len(result['chunks'])==2*len(sections)
    assert all(indices==[0,1] for indices in seen.values())
    assert [row['section_id'] for row in result['chunks']]==[
        section['section_id'] for section in sections for _ in range(2)]


def test_ordered_failure_stops_successors_and_observes_inflight_unknown(live_task):
    task=deepcopy(live_task);body=db.loads(task['payload'],{})
    body['ai_runtime']={**policy.frozen(task),'max_parallel_checks':2};task['payload']=body
    both_started=threading.Barrier(2);failed=threading.Event();calls=[]
    def invalid():
        calls.append('a0');both_started.wait(10);failed.set()
        raise ValueError('invalid review')
    def unknown():
        calls.append('b0');both_started.wait(10);assert failed.wait(10)
        raise provider.ProviderError('inflight unknown',unknown=True)
    def successor():
        calls.append('successor');return 'must not run'
    with pytest.raises(provider.ProviderError,match='inflight unknown'):
        parallel.run(task,{'a0':invalid,'b0':unknown,'a1':successor,'b1':successor,'c0':successor},
                     serial_keys={'a0':'a','b0':'b','a1':'a','b1':'b','c0':'c'})
    assert set(calls)=={'a0','b0'}


def test_ordered_callbacks_keep_successful_sibling_on_caller(live_task):
    caller=threading.get_ident();seen=[]
    def completed(name,value):seen.append((name,value,threading.get_ident()))
    result=parallel.run(live_task,{'a0':lambda:1,'b0':lambda:2,'a1':lambda:3},
                        serial_keys={'a0':'a','b0':'b','a1':'a'},on_result=completed)
    assert list(result)==['a0','b0','a1'] and result=={'a0':1,'b0':2,'a1':3}
    assert {row[2] for row in seen}=={caller}


@pytest.mark.parametrize('serial',['transaction','attempt_budget'])
def test_ordered_checks_preserve_shared_serial_scopes(live_task,serial):
    from contextlib import nullcontext
    caller=threading.get_ident()
    with (db.transaction() if serial=='transaction' else provider.attempt_budget(2)):
        result=parallel.run(live_task,{'a':threading.get_ident,'b':threading.get_ident},
                            serial_keys={'a':'chapter','b':'chapter'})
    assert set(result.values())=={caller}
