"""The agent stage fence shares the native manuscript resume acknowledgement."""
import json
import httpx
import pytest
from test_workbench import client  # noqa: F401
from test_agent_gpt_failover import configure,success
from app import db,provider
from app.writing_agent import provider_adapter


@pytest.mark.parametrize('changed_frame',[False,True])
def test_persisted_ack_allows_new_attempt_without_reusing_or_settling_unknown(client,monkeypatch,changed_frame):
    _,profile,task=configure(client);sent=[]
    def handle(request):
        sent.append(request)
        if len(sent)==1:raise httpx.ReadTimeout('uncertain API response',request=request)
        return success('openai')
    monkeypatch.setattr(provider,'client',lambda cfg:httpx.Client(transport=httpx.MockTransport(handle)))
    with pytest.raises(provider.ProviderError):
        provider_adapter.call(task,profile,'Use original evidence.',{'question':'Original.'},{'stage':'paper_chunk'})
    old=db.one('SELECT id FROM generation_runs WHERE task_id=?',(task['id'],))['id']
    db.execute('UPDATE generation_runs SET reserved=.25 WHERE id=?',(old,))
    payload=db.loads(db.one('SELECT payload FROM tasks WHERE id=?',(task['id'],))['payload'])
    payload['acknowledged_run_ids']=[old]
    db.execute('UPDATE tasks SET payload=? WHERE id=?',(db.dumps(payload),task['id']))
    result=provider_adapter.call(task,profile,'Use original evidence.',
        {'question':'Current supplied originals.' if changed_frame else 'Original.'},{'stage':'paper_chunk'})
    assert db.loads(result['text'])['ok'] is True and len(sent)==2
    retained=db.one('SELECT status,reserved,cost FROM generation_runs WHERE id=?',(old,))
    assert retained['status']=='outcome_unknown' and retained['reserved']==.25 and retained['cost'] is None


@pytest.mark.parametrize('state',['pending','sent','completed_invalid','outcome_unknown'])
def test_inflight_partial_and_unacknowledged_outcomes_still_block(client,monkeypatch,state):
    _,profile,task=configure(client);sent=[]
    def handle(request):
        sent.append(request);raise httpx.ReadTimeout('unknown',request=request)
    monkeypatch.setattr(provider,'client',lambda cfg:httpx.Client(transport=httpx.MockTransport(handle)))
    with pytest.raises(provider.ProviderError):
        provider_adapter.call(task,profile,'Original.',{'question':'Original.'},{'stage':'paper_chunk'})
    old=db.one('SELECT id FROM generation_runs WHERE task_id=?',(task['id'],))['id']
    db.execute('UPDATE generation_runs SET status=? WHERE id=?',(state,old))
    if state!='outcome_unknown':
        payload=db.loads(db.one('SELECT payload FROM tasks WHERE id=?',(task['id'],))['payload'])
        payload['acknowledged_run_ids']=[old]
        db.execute('UPDATE tasks SET payload=? WHERE id=?',(db.dumps(payload),task['id']))
    forged={**task,'payload':db.dumps({'acknowledged_run_ids':[old]})}
    with pytest.raises(provider.ProviderError):
        provider_adapter.call(forged,profile,'Changed.',{'question':'Changed.'},{'stage':'paper_chunk'})
    assert len(sent)==1


@pytest.mark.parametrize('case',[
    'valid','unacknowledged','transient_ack','wrong_finish','unpriced','same_attempt',
    'oversized','different_section','pending','sent',
])
def test_length_recovery_reopens_only_verified_smaller_archived_chapter(client,monkeypatch,case):
    from app import security
    from app.review_length_recovery import POLICY
    from test_workbench import section
    pid,profile,task=configure(client);sid=section(client,pid);sent=[]
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],))
    task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    def handle(request):
        sent.append(request)
        if len(sent)==1:
            return httpx.Response(200,json={'choices':[{'message':{'content':'saved partial'},
                'finish_reason':'length'}],'usage':{'prompt_tokens':10,'completion_tokens':20}})
        return success('openai')
    monkeypatch.setattr(provider,'client',lambda cfg:httpx.Client(transport=httpx.MockTransport(handle)))
    with pytest.raises(provider.ProviderError):
        provider_adapter.call(task,profile,'Original.',{'question':'Full original chapter.'},
                              {'stage':'paper_chunk','section_id':sid})
    old=db.one('SELECT id,manifest FROM generation_runs WHERE task_id=?',(task['id'],))
    meta=db.loads(old['manifest']);saved=db.loads(security.safe_object(meta['output_blob']).read_text(encoding='utf8'))
    if case=='wrong_finish':
        saved['finish']='stop';meta['output_blob']=security.put_blob(db.dumps(saved).encode())
    status=case if case in ('pending','sent') else 'completed_invalid'
    db.execute('UPDATE generation_runs SET status=?,cost=?,manifest=? WHERE id=?',
               (status,None if case=='unpriced' else .1,db.dumps(meta),old['id']))
    payload=db.loads(task['payload'],{})
    payload['acknowledged_run_ids']=[] if case in ('unacknowledged','transient_ack') else [old['id']]
    db.execute('UPDATE tasks SET payload=?,attempt=? WHERE id=?',
               (db.dumps(payload),1 if case=='same_attempt' else 2,task['id']))
    task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    if case=='transient_ack':task['payload']=db.dumps({'acknowledged_run_ids':[old['id']]})
    manifest={'stage':'paper_chunk','section_id':'different' if case=='different_section' else sid,
        'review_length_recovery_policy':POLICY,'review_length_recovery_run_ids':[old['id']],
        'review_recovery_passage_count':4 if case=='oversized' else 2,
        'review_recovery_original_count':5}
    # A different chapter can progress independently, but cannot unlock its old slot.
    if case in ('valid','different_section'):
        result=provider_adapter.call(task,profile,'Original.',{'question':'Smaller original passages.'},manifest)
        assert db.loads(result['text'])['ok'] is True
        assert len(sent)==2
    else:
        with pytest.raises(provider.ProviderError):
            provider_adapter.call(task,profile,'Original.',{'question':'Smaller original passages.'},manifest)
        assert len(sent)==1
    retained=db.one('SELECT status,cost,manifest FROM generation_runs WHERE id=?',(old['id'],))
    assert retained['status']==status and retained['cost']==(None if case=='unpriced' else .1)
    assert retained['manifest']==db.dumps(meta)
