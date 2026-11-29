"""Real review ledger, bounded parallel transport, and incremental checkpoints."""
from copy import deepcopy
import threading
import time

import pytest

from test_workbench import client  # noqa: F401
from test_ai_runtime import live_task  # noqa: F401
from test_paper_writing import finish  # noqa: F401
from test_paper_review_coverage import inner, manuscript, base_manuscript  # noqa: F401
from app import db, documents, paper_writing, provider, tasks
from app.ai_runtime import parallel, policy
from app.writing_agent import paper_pipeline, provider_adapter


def review_case(env, maximum=3):
    _,output=finish(env)
    # Exercise new chapter requests; an identical second task now correctly
    # reuses the completed chapter reviews from finish().
    output=deepcopy(output)
    for section in output['paper_sections']:
        section['document']['content'].append(documents.text_document('独立并行核验夹具。')['content'][0])
    policy.save({'max_parallel_checks':maximum})
    profile_id=paper_writing.review_profile(env['pid'],'primary')
    body={'profile_id':profile_id,'paper_hash':output['paper_hash']}
    task=tasks.enqueue(env['pid'],'agent_paper_review',body)
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],))
    return db.one('SELECT * FROM tasks WHERE id=?',(task['id'],)),body,output['paper_sections']


def test_real_full_review_overlaps_chapters_and_checkpoints_on_calling_thread(manuscript,monkeypatch):
    task,body,sections=review_case(manuscript)
    original=provider.generate
    lock=threading.Lock();barrier=threading.Barrier(3)
    active=peak=entered=0;progress_threads=[];checkpoints=[]
    def transport(system,user,images=None):
        nonlocal active,peak,entered
        payload=inner(user)
        if not payload.get('scope','').startswith('连续原文单元'):
            return original(system,user,images)
        with lock:
            active+=1;entered+=1;number=entered;peak=max(peak,active)
        try:
            if number<=3:barrier.wait(timeout=10)
            time.sleep(.02*(4-number) if number<=3 else .01)
            return original(system,user,images)
        finally:
            with lock:active-=1
    monkeypatch.setattr(provider,'generate',transport)
    def progress(value):
        progress_threads.append(threading.get_ident());checkpoints.append(deepcopy(value))
    result=paper_pipeline.review(task,body,sections,progress)
    assert peak==3 and result['coverage_complete']
    assert set(progress_threads)=={threading.get_ident()}
    assert [r['section_id'] for r in result['chunks']]==[r['section_id'] for r in sections]
    assert [len(value['chunks']) for value in checkpoints[:len(sections)]]==list(range(1,len(sections)+1))
    rows=db.rows("SELECT manifest FROM generation_runs WHERE task_id=? AND json_extract(manifest,'$.stage')='paper_chunk'",(task['id'],))
    manifests=[db.loads(row['manifest']) for row in rows]
    assert {row['section_id'] for row in manifests}=={row['section_id'] for row in sections}
    assert len({row['agent_stage_key'] for row in manifests})==len(sections)
    assert all(row['paper_chunk_index']==0 for row in manifests)
    assert not any(value['coverage_complete'] for value in checkpoints)


def test_successful_sibling_is_checkpointed_on_failure_and_replayed_without_new_send(manuscript,monkeypatch):
    task,body,sections=review_case(manuscript,maximum=2)
    original=provider_adapter.call
    good,bad=sections[0]['section_id'],sections[1]['section_id']
    started=threading.Event();published=threading.Event();fail=[True];progress=[]
    def call(owner,profile,system,payload,manifest,*args,**kwargs):
        sid=manifest.get('section_id')
        if manifest['stage']=='paper_chunk' and fail[0]:
            if sid==good:started.set()
            if sid==bad:
                assert started.wait(10) and published.wait(10)
                raise ValueError('synthetic returned-review failure')
        return original(owner,profile,system,payload,manifest,*args,**kwargs)
    monkeypatch.setattr(provider_adapter,'call',call)
    def checkpoint(value):
        progress.append(deepcopy(value))
        if any(row['section_id']==good for row in value['chunks']):published.set()
    with pytest.raises(ValueError,match='returned-review failure'):
        paper_pipeline.review(task,body,sections,checkpoint)
    assert progress and not progress[-1]['coverage_complete']
    assert good in {row['section_id'] for row in progress[-1]['chunks']}
    before=db.rows("SELECT id FROM generation_runs WHERE task_id=? AND json_extract(manifest,'$.stage')='paper_chunk' AND json_extract(manifest,'$.section_id')=?",(task['id'],good))
    assert len(before)==1
    fail[0]=False
    result=paper_pipeline.review(task,body,sections)
    after=db.rows("SELECT id FROM generation_runs WHERE task_id=? AND json_extract(manifest,'$.stage')='paper_chunk' AND json_extract(manifest,'$.section_id')=?",(task['id'],good))
    assert after==before and result['coverage_complete']
    assert result['chunks'][0]['coverage_receipt']['initial_run_id']==before[0]['id']


def test_historical_review_slots_remain_serial_and_replay_the_same_paid_requests(manuscript,monkeypatch):
    task,body,sections=review_case(manuscript)
    db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,cost,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
        ('old-slot-marker',task['id'],task['project_id'],'failed','fixture','openai',db.dumps({'stage':'paper_chunk'}),0,db.now()))
    original=provider_adapter.call;threads=[]
    def call(owner,profile,system,payload,manifest,*args,**kwargs):
        if manifest['stage']=='paper_chunk':
            threads.append(threading.get_ident())
            assert 'section_id' not in manifest and 'paper_chunk_index' not in manifest
        return original(owner,profile,system,payload,manifest,*args,**kwargs)
    monkeypatch.setattr(provider_adapter,'call',call)
    first=paper_pipeline.review(task,body,sections)
    count=db.one('SELECT COUNT(*) n FROM generation_runs WHERE task_id=?',(task['id'],))['n']
    second=paper_pipeline.review(task,body,sections)
    assert first['coverage_complete'] and second['coverage_complete']
    assert set(threads)=={threading.get_ident()}
    assert db.one('SELECT COUNT(*) n FROM generation_runs WHERE task_id=?',(task['id'],))['n']==count


def test_multiple_blocks_in_each_chapter_remain_ordered_and_keep_complete_overlap(manuscript,monkeypatch):
    task,body,sections=review_case(manuscript)
    sections=deepcopy(sections)
    for section in sections:
        section['document']={'type':'doc','content':[
            documents.text_document('本章原文'+str(index))['content'][0] for index in range(3)]}
    from app.paper_review_wire import expand
    from app import paper_review_sources
    def budget(task,system,payload,manifest,cfg):
        payload=expand(payload)
        return 1000000 if len(payload.get('passages',[]))>2 else 0
    monkeypatch.setattr(paper_review_sources,'prepared_input_estimate',budget)
    original=provider_adapter.call;positions={};active=set();lock=threading.Lock()
    def call(owner,profile,system,payload,manifest,*args,**kwargs):
        if manifest['stage']!='paper_chunk':return original(owner,profile,system,payload,manifest,*args,**kwargs)
        sid=manifest['section_id']
        with lock:
            assert sid not in active
            active.add(sid);positions.setdefault(sid,[]).append(manifest['paper_chunk_index'])
        try:return original(owner,profile,system,payload,manifest,*args,**kwargs)
        finally:
            with lock:active.remove(sid)
    monkeypatch.setattr(provider_adapter,'call',call)
    result=paper_pipeline.review(task,body,sections)
    assert result['coverage_complete'] and len(result['chunks'])==2*len(sections)
    assert all(value==[0,1] for value in positions.values())
    for section in sections:
        chunks=[row for row in result['chunks'] if row['section_id']==section['section_id']]
        assert chunks[0]['node_ids'][-1]==chunks[1]['node_ids'][0]
        assert {node for row in chunks for node in row['node_ids']}=={
            node['attrs']['nodeId'] for node in section['document']['content']}


def test_new_chapter_slots_cannot_bypass_an_unacknowledged_review_request(manuscript,monkeypatch):
    task,body,sections=review_case(manuscript)
    db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,created_at) VALUES(?,?,?,?,?,?,?,?)',
        ('unknown-review',task['id'],task['project_id'],'outcome_unknown','fixture','openai',
         db.dumps({'stage':'paper_chunk','section_id':sections[0]['section_id'],'task_attempt':1}),db.now()))
    monkeypatch.setattr(provider_adapter,'call',lambda *a,**k:pytest.fail('unacknowledged task dispatched another chapter'))
    with pytest.raises(provider.ProviderError) as error:paper_pipeline.review(task,body,sections)
    assert error.value.unknown


@pytest.mark.parametrize('serial',[False,True])
def test_completion_callbacks_run_on_caller_and_keep_result_order(live_task,serial):
    seen=[];thread=threading.get_ident()
    def completed(name,result):seen.append((name,result,threading.get_ident()))
    if serial:
        with provider.attempt_budget(2):
            result=parallel.run(live_task,{'a':lambda:1,'b':lambda:2},on_result=completed)
    else:
        result=parallel.run(live_task,{'a':lambda:1,'b':lambda:2},on_result=completed)
    assert result=={'a':1,'b':2} and list(result)==['a','b']
    assert {row[2] for row in seen}=={thread}


def test_callback_failure_observes_inflight_unknown_before_raising(live_task):
    ready=threading.Event();failed_callback=threading.Event();seen=[]
    def completed(name,result):
        seen.append(name);failed_callback.set()
        raise RuntimeError('checkpoint could not publish')
    def success():
        assert ready.wait(10)
        return 'saved response'
    def unknown():
        ready.set();assert failed_callback.wait(10)
        raise provider.ProviderError('already sent unknown',unknown=True)
    with pytest.raises(provider.ProviderError,match='already sent unknown') as error:
        parallel.run(live_task,{'success':success,'unknown':unknown},on_result=completed)
    assert error.value.unknown and seen==['success']


def test_cross_review_preserves_disabled_thinking_and_length_cannot_complete(manuscript,monkeypatch):
    task,body,sections=review_case(manuscript)
    original=provider_adapter.call;seen=[];progress=[]
    original_session=paper_pipeline.profiles.for_session
    def frozen_configuration(*args,**kwargs):
        profile,config,key=original_session(*args,**kwargs)
        return profile,{**config,'thinking_enabled':False,'reasoning_effort':None},key
    monkeypatch.setattr(paper_pipeline.profiles,'for_session',frozen_configuration)
    def call(owner,profile,system,payload,manifest,*args,**kwargs):
        if manifest['stage']=='paper_cross_passages':
            seen.append((payload,manifest))
            raise provider.ProviderError('fixture archived output length failure')
        return original(owner,profile,system,payload,manifest,*args,**kwargs)
    monkeypatch.setattr(provider_adapter,'call',call)
    with pytest.raises(provider.ProviderError,match='length failure'):
        paper_pipeline.review(task,body,sections,lambda value:progress.append(deepcopy(value)))
    assert len(seen)==1
    payload,manifest=seen[0];options=manifest['request_options']
    from app.provider_capabilities import options as validate_options
    validated,_=validate_options(options)
    assert validated.effective['thinking_enabled'] is False
    assert validated.effective.get('reasoning_effort') is None
    assert options['max_output_tokens']<=8192
    assert {p['section_id'] for p in payload['passages']}=={s['section_id'] for s in sections}
    assert progress and all(not value['coverage_complete'] for value in progress)
    assert not progress[-1]['cross_passage_checks']


@pytest.mark.parametrize('thinking,effort',[(False,None),(True,'low'),(True,'high')])
def test_length_recovery_options_pass_real_provider_configuration(manuscript,monkeypatch,thinking,effort):
    from app import review_length_recovery
    from app.provider_capabilities import options as validate_options
    task,body,sections=review_case(manuscript)
    original_session=paper_pipeline.profiles.for_session
    def frozen_configuration(*args,**kwargs):
        profile,config,key=original_session(*args,**kwargs)
        return profile,{**config,'thinking_enabled':thinking,'reasoning_effort':effort},key
    monkeypatch.setattr(paper_pipeline.profiles,'for_session',frozen_configuration)
    target=sections[-1]['section_id']
    monkeypatch.setattr(review_length_recovery,'confirmed',lambda owner,sid:
        [{'run_id':'priced-length-failure','scope_id':'older-parent'}] if sid==target else [])
    original=provider_adapter.call;seen=[]
    def call(owner,profile,system,payload,manifest,*args,**kwargs):
        if manifest['stage']=='paper_chunk' and manifest.get('section_id')==target:
            requested=manifest['request_options'];validated,_=validate_options(requested)
            seen.append(validated.effective)
        return original(owner,profile,system,payload,manifest,*args,**kwargs)
    monkeypatch.setattr(provider_adapter,'call',call)
    result=paper_pipeline.review(task,body,sections)
    assert result['coverage_complete'] and seen
    assert all(row['thinking_enabled'] is thinking and row.get('reasoning_effort')==effort for row in seen)
