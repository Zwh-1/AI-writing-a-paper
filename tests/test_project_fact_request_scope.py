"""One canonical scope must cover locks, caches, and unresolved paid requests."""
from copy import deepcopy
from pathlib import Path

import pytest
from fastapi import HTTPException

from app import db, project_fact_memory as memory, project_grounding, project_understanding, tasks, writing_flow
from app.section_evidence_policy import resolve
from app.writing_agent.common import digest
from app.writing_agent import evidence
from test_writing_agent import env  # noqa: F401


def test_scope_is_stable_before_and_after_default_policy_expansion(env):
    task=tasks.enqueue(env['pid'],'write',{'section_id':env['sid'],'operation':'generate'})
    grounding={'snapshot_id':env['snapshot']['id']}
    context={'project':{'title':'same request'}};unchanged=deepcopy(context)
    original=memory.scope(task,context,grounding)
    assert context==unchanged
    enriched={**context,'section_evidence_policy':resolve({'kind':'system_design'})}
    assert original==memory.scope(task,enriched,grounding)
    # Completed v3 cards keep their existing explicit-policy identity.
    assert original[0]=='project.fact.cards.v3' and original[-2]==enriched['section_evidence_policy']
    different={**context,'section':{'kind':'implementation'}}
    assert memory.scope(task,different,grounding)!=original


def test_lock_identity_is_shared_by_sparse_and_enriched_context(tmp_path,monkeypatch):
    monkeypatch.setattr(db,'DB_PATH',tmp_path/'isolated.sqlite3')
    locks=[]
    class Lock:
        def __init__(self,name,timeout):locks.append(Path(name).name)
        def __enter__(self):return self
        def __exit__(self,*args):return False
    import filelock
    monkeypatch.setattr(filelock,'FileLock',Lock)
    @memory.singleflight
    def prepared(task,section,context,manifest,writer_system):return True
    task={'project_id':'isolated'};section={'id':'section','kind':'system_design'}
    sparse={'project_grounding':{'snapshot_id':'snapshot'}}
    enriched={**sparse,'section_evidence_policy':resolve(section)}
    assert prepared(task,section,sparse,{},'test')
    assert prepared(task,section,enriched,{},'test')
    assert len(locks)==2 and locks[0]==locks[1]
    assert 'section_evidence_policy' not in sparse


def test_explicit_policy_scope_never_queries_the_database(monkeypatch):
    monkeypatch.setattr(db,'one',lambda *a,**kw:pytest.fail('explicit policy needs no lookup'))
    context={'section_evidence_policy':resolve({'kind':'system_design'})}
    value=memory.scope({'project_id':'p'},context,{'snapshot_id':'s'})
    assert value[-2]==context['section_evidence_policy']


@pytest.mark.parametrize('owner',['other_task',None],ids=['owned','unowned'])
@pytest.mark.parametrize('status',['pending','sent','outcome_unknown'])
@pytest.mark.parametrize('legacy',[False,True],ids=['canonical','legacy-missing-policy'])
def test_unresolved_requests_block_resend_without_rewriting_ledger(env,monkeypatch,status,legacy,owner):
    grounding,items=project_grounding.collect(env['pid'],env['snapshot']['id'],{'kind':'system_design'},'enabled')
    context={'project':{'title':'same scope'},'project_grounding':grounding,
        'project_evidence':[{**evidence.for_model(item),
            'origin_type':item['origin_type'],'origin_id':item['origin_id']} for item in items]}
    prior=tasks.enqueue(env['pid'],'write',{'section_id':env['sid'],'operation':'generate'})
    task=tasks.enqueue(env['pid'],'write',{'section_id':env['sid'],'operation':'generate','instruction':'retry'})
    value=memory.scope(task,context,grounding)
    if legacy:value[-2]=None
    identity=db.uid()
    db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,reserved,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
        (identity,prior['id'] if owner else None,env['pid'],status,'synthetic','openai',db.dumps({'project_fact_scope_hash':digest(value)}),1,db.now()))
    before=db.one('SELECT * FROM generation_runs WHERE id=?',(identity,))
    monkeypatch.setattr(writing_flow,'_cached_call',lambda *a,**kw:pytest.fail('unresolved request must not be sent again'))
    with pytest.raises(HTTPException) as error:
        project_understanding.prepare(task,{'id':env['sid'],'kind':'system_design'},context,{},'writer')
    assert error.value.detail['code']=='PROJECT_UNDERSTANDING_REQUEST_UNRESOLVED'
    assert error.value.detail['run_id']==identity
    assert db.one('SELECT * FROM generation_runs WHERE id=?',(identity,))==before
    assert db.one('SELECT count(*) n FROM generation_runs WHERE project_id=?',(env['pid'],))['n']==1


def test_different_research_instruction_has_a_separate_request_scope():
    task={'project_id':'p'};grounding={'snapshot_id':'snapshot'}
    base={'section':{'kind':'system_design'},'instruction':'核对数据库提交逻辑'}
    other={**base,'instruction':'核对授权和撤销逻辑'}
    assert not set(memory.request_scope_hashes(task,base,grounding)) & set(memory.request_scope_hashes(task,other,grounding))


def test_concurrent_sparse_and_enriched_requests_share_one_pending_send(env,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    grounding,items=project_grounding.collect(env['pid'],env['snapshot']['id'],{'kind':'system_design'},'enabled')
    sparse={'project':{'title':'same concurrent scope'},'project_grounding':grounding,
        'project_evidence':[{**evidence.for_model(item),'origin_type':item['origin_type'],'origin_id':item['origin_id']} for item in items]}
    enriched={**deepcopy(sparse),'section_evidence_policy':resolve({'kind':'system_design'})}
    first=tasks.enqueue(env['pid'],'write',{'section_id':env['sid'],'operation':'generate'})
    second=tasks.enqueue(env['pid'],'write',{'section_id':env['sid'],'operation':'generate','instruction':'second'})
    entered=Event();release=Event();started_second=Event();calls=[]
    def pending(task,system,request,manifest,**kwargs):
        calls.append(task['id']);identity=db.uid()
        db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,reserved,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
            (identity,task['id'],env['pid'],'pending','synthetic','openai',db.dumps(manifest),1,db.now()))
        entered.set()
        assert release.wait(10)
        raise HTTPException(409,{'code':'SIMULATED_PENDING_REQUEST'})
    monkeypatch.setattr(writing_flow,'_cached_call',pending)
    def prepare(task,context,mark=False):
        if mark:started_second.set()
        try:
            project_understanding.prepare(task,{'id':env['sid'],'kind':'system_design'},context,{},'writer')
        except HTTPException as error:return error.detail['code']
    with ThreadPoolExecutor(max_workers=2) as pool:
        one=pool.submit(prepare,first,deepcopy(sparse))
        try:
            assert entered.wait(10)
            two=pool.submit(prepare,second,deepcopy(enriched),True)
            assert started_second.wait(10)
        finally:release.set()
        assert one.result(timeout=10)=='SIMULATED_PENDING_REQUEST'
        assert two.result(timeout=10)=='PROJECT_UNDERSTANDING_REQUEST_UNRESOLVED'
    assert calls==[first['id']]
    assert db.one('SELECT count(*) n FROM generation_runs WHERE project_id=?',(env['pid'],))['n']==1
