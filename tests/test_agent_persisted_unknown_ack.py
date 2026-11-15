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
