"""A usage-only SSE frame must not erase the gateway's terminal error."""
import json
import httpx
import pytest
from test_workbench import client  # noqa: F401
from app import provider,provider_stream,request_execution


def test_error_message_survives_usage_only_tail_without_replay(client,monkeypatch):
    events=[{'id':'failed-remote','error':{'code':'quota_gate','message':'request rejected by upstream'},'choices':[]},
            {'id':'failed-remote','choices':[],'usage':{'prompt_tokens':115422,'input_tokens':0,'completion_tokens':0}}]
    wire=''.join('data: '+json.dumps(e)+'\n\n' for e in events)+'data: [DONE]\n\n'
    sent=[];saved=[]
    def handler(request):sent.append(request);return httpx.Response(200,headers={'content-type':'text/event-stream'},content=wire.encode())
    monkeypatch.setattr(provider,'client',lambda cfg:httpx.Client(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(request_execution,'terminal',saved.append)
    with provider.request_scope({**provider.DEFAULT,'protocol':'openai'},'fixture-key'):
        with pytest.raises(provider.ProviderError,match='request rejected by upstream') as raised:
            provider_stream.generate('system','question')
    assert len(sent)==1 and not raised.value.unknown
    result=raised.value.response_result
    assert result['text']=='' and result['cost'] is None
    assert result['usage']['input_tokens'] is None
    assert result['stream_outcome']['provider_error']==events[0]['error']
    assert saved[-1]['event']==events[0]
    assert saved[-1]['raw_usage']==events[1]['usage']


def test_success_terminal_is_not_replaced_by_late_error(client,monkeypatch):
    events=[{'choices':[{'delta':{'content':'done'},'finish_reason':'stop'}]},
            {'choices':[],'error':{'message':'late diagnostic'}},
            {'choices':[],'usage':{'prompt_tokens':2,'completion_tokens':1}}]
    wire=''.join('data: '+json.dumps(e)+'\n\n' for e in events)
    saved=[]
    monkeypatch.setattr(provider,'client',lambda cfg:httpx.Client(transport=httpx.MockTransport(lambda r:httpx.Response(200,headers={'content-type':'text/event-stream'},content=wire.encode()))))
    monkeypatch.setattr(request_execution,'terminal',saved.append)
    with provider.request_scope({**provider.DEFAULT,'protocol':'openai'},'fixture-key'):
        result=provider_stream.generate('system','question')
    assert result['text']=='done' and result['stream_outcome']['terminal_status']=='stop'
    assert 'error_after_terminal' in result['stream_outcome']['warnings']
    assert saved[-1]['event']==events[0] and saved[-1]['raw_usage']==events[2]['usage']
