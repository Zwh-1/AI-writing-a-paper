"""Pure text agent review follows the configured SSE transport without losing receipts."""
import json
import httpx
import pytest
from test_workbench import client  # noqa: F401
from test_agent_gpt_failover import configure,success
from app import db,provider,security
from app.writing_agent import provider_adapter,profiles
from app import provider_request


def configured(client):
    pid,profile,task=configure(client)
    db.set_setting('provider',{**provider.config(),'streaming':True})
    db.execute("UPDATE tasks SET status='running' WHERE id=?",(task['id'],))
    task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    assert profiles.get(pid,profile['id'])['configuration_current']
    return pid,profile,task


def event(value):return 'data: '+json.dumps(value,ensure_ascii=False)+'\n\n'


def test_complete_text_sse_is_parsed_and_preserved_in_original_ledger(client,monkeypatch):
    _,profile,task=configured(client);sent=[]
    body=(event({'id':'stream-1','model':'deepseek-agent','choices':[{'delta':{'content':'{"ok":'},'finish_reason':None}]})+
          event({'id':'stream-1','choices':[{'delta':{'content':'true}'},'finish_reason':None}]})+
          event({'id':'stream-1','choices':[{'delta':{},'finish_reason':'stop'}]})+
          event({'id':'stream-1','choices':[],'usage':{'prompt_tokens':13,'completion_tokens':7,'total_tokens':20}})+
          'data: [DONE]\n\n')
    def handle(request):
        sent.append(request);assert json.loads(request.content)['stream'] is True
        return httpx.Response(200,text=body,headers={'content-type':'text/event-stream'})
    monkeypatch.setattr(provider,'client',lambda cfg:httpx.Client(transport=httpx.MockTransport(handle)))
    result=provider_adapter.call(task,profile,'Return JSON.',{'question':'Review originals.'},{'stage':'paper_chunk'})
    assert db.loads(result['text'])=={'ok':True} and len(sent)==1
    run=db.one('SELECT * FROM generation_runs WHERE task_id=?',(task['id'],))
    assert run['status']=='completed'
    text=''.join(row['text'] for row in db.rows('SELECT text FROM stream_chunks WHERE run_id=? ORDER BY seq',(run['id'],)))
    assert text=='{"ok":true}'
    assert db.loads(run['usage'])['input_tokens']==13


def test_usage_only_sse_never_becomes_a_completed_review(client,monkeypatch):
    _,profile,task=configured(client)
    body=event({'id':'','model':'deepseek-agent','choices':[],
        'usage':{'prompt_tokens':13,'completion_tokens':0,'total_tokens':13}})+'data: [DONE]\n\n'
    monkeypatch.setattr(provider,'client',lambda cfg:httpx.Client(transport=httpx.MockTransport(
        lambda request:httpx.Response(200,text=body,headers={'content-type':'text/event-stream'}))))
    with pytest.raises(provider.ProviderError) as raised:
        provider_adapter.call(task,profile,'Return JSON.',{'question':'Review.'},{'stage':'paper_chunk'})
    assert raised.value.unknown
    run=db.one('SELECT * FROM generation_runs WHERE task_id=?',(task['id'],))
    assert run['status']=='outcome_unknown' and run['cost'] is None
    evidence=db.loads(run['manifest'])['response_evidence']
    assert evidence['content_type']=='text/event-stream'
    assert 'prompt_tokens' in security.safe_object(evidence['sse_lines_blob']).read_text(encoding='utf-8')


def test_cut_sse_keeps_partial_text_and_prevents_replay_without_consent(client,monkeypatch):
    _,profile,task=configured(client);sent=[]
    class Cut(httpx.SyncByteStream):
        def __iter__(self):
            yield event({'id':'cut','choices':[{'delta':{'content':'{"partial":'},'finish_reason':None}]}).encode()
            raise httpx.ReadError('stream interrupted')
    def handle(request):
        sent.append(request);return httpx.Response(200,stream=Cut(),headers={'content-type':'text/event-stream'})
    monkeypatch.setattr(provider,'client',lambda cfg:httpx.Client(transport=httpx.MockTransport(handle)))
    args=(task,profile,'Return JSON.',{'question':'Review.'},{'stage':'paper_chunk'})
    with pytest.raises(provider.ProviderError):provider_adapter.call(*args)
    with pytest.raises(provider.ProviderError):provider_adapter.call(*args)
    assert len(sent)==1
    run=db.one('SELECT * FROM generation_runs WHERE task_id=?',(task['id'],))
    assert run['status']=='outcome_unknown' and run['cost'] is None
    assert ''.join(r['text'] for r in db.rows('SELECT text FROM stream_chunks WHERE run_id=? ORDER BY seq',(run['id'],)))=='{"partial":'
    assert db.loads(run['manifest'])['response_evidence']['sse_lines_blob']


def test_declared_tools_keep_nonstreaming_tool_envelope(client,monkeypatch):
    _,profile,task=configured(client);sent=[]
    def handle(request):
        sent.append(request);assert json.loads(request.content)['stream'] is False
        return success('openai',tool=True)
    monkeypatch.setattr(provider,'client',lambda cfg:httpx.Client(transport=httpx.MockTransport(handle)))
    tools=[{'type':'function','function':{'name':'read_document','parameters':{'type':'object'}}}]
    result=provider_adapter.call(task,profile,'Use declared tools.',{}, {'stage':'tool_round'},tools)
    assert len(sent)==1 and result['tool_calls'][0]['name']=='read_document'


@pytest.mark.parametrize('mode',['tools','history','items','responses','unmarked'])
def test_streaming_exception_cannot_admit_native_tools_or_history(client,mode):
    configured(client)
    cfg={**provider.config(),'agent_transport':True,'agent_text_streaming':True}
    frame={'messages':[{'role':'user','content':'Return JSON.'}],'tools':[]}
    if mode=='tools':frame['tools']=[{'type':'function','function':{'name':'read','parameters':{}}}]
    elif mode=='history':frame['messages'].append({'role':'tool','content':'Prior tool result.'})
    elif mode=='items':frame['items']=[]
    elif mode=='responses':cfg['protocol']='responses'
    else:cfg.pop('agent_text_streaming')
    with pytest.raises(provider.ProviderError):
        provider_request.prepare('Return JSON.',db.dumps(frame),cfg,streaming=True,key='fixture')


@pytest.mark.parametrize('endpoint_stream,frozen_text,expected',[(False,True,False),(True,False,False),(True,True,True)])
def test_endpoint_and_scoped_text_transport_must_both_allow_streaming(endpoint_stream,frozen_text,expected):
    endpoint={**provider.DEFAULT,'streaming':endpoint_stream}
    frozen={**endpoint,'streaming':True,'agent_transport':True,'agent_text_streaming':frozen_text}
    actual=provider_request.resolve_attempt_config(endpoint,frozen,{})
    assert actual['streaming'] is expected and actual['agent_text_streaming'] is expected
