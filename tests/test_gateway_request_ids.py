"""Retain relay billing IDs even when a paid response stream breaks."""
import json
import httpx
import pytest
from test_workbench import client  # noqa: F401
from app import provider, provider_stream, request_execution
from app.writing_agent import provider_adapter


@pytest.mark.parametrize('header', ['x-request-id', 'x-oneapi-request-id', 'x-new-api-request-id'])
def test_response_evidence_retains_gateway_billing_id(header):
    response = httpx.Response(200, headers={header: 'gateway-bill-id'}, json={'id': 'model-response-id'})
    evidence = provider.response_evidence(response, response.json())
    assert evidence['provider_request_id'] == 'gateway-bill-id'
    assert evidence['response_id'] == 'model-response-id'


def test_existing_openai_request_id_keeps_precedence():
    response = httpx.Response(200, headers={'x-request-id': 'original', 'x-oneapi-request-id': 'alternate'})
    assert provider.response_request_id(response) == 'original'


def test_execution_event_retains_gateway_billing_id(monkeypatch):
    events = []
    monkeypatch.setattr(request_execution, '_event', lambda *args: events.append(args))
    token = request_execution._SCOPE.set({'active': {'id': 'attempt-id'}})
    try:
        request_execution.response_received(httpx.Response(200, headers={'X-Oneapi-Request-Id': 'bill-id'}))
    finally:
        request_execution._SCOPE.reset(token)
    assert events[0][2]['provider_request_id'] == 'bill-id'


def test_successful_stream_retains_gateway_billing_id(client, monkeypatch):
    event = {'id': 'upstream-id', 'choices': [{'delta': {'content': 'done'}, 'finish_reason': 'stop'}],
             'usage': {'prompt_tokens': 2, 'completion_tokens': 1}}
    response = lambda request: httpx.Response(200, headers={
        'content-type': 'text/event-stream', 'x-oneapi-request-id': 'bill-id'},
        content=('data: ' + json.dumps(event) + '\n\n').encode())
    monkeypatch.setattr(provider, 'client', lambda cfg: httpx.Client(transport=httpx.MockTransport(response)))
    with provider.request_scope({**provider.DEFAULT, 'protocol': 'openai'}, 'fixture-key'):
        result = provider_stream.generate('system', 'question')
    assert result['response_evidence']['provider_request_id'] == 'bill-id'


def test_broken_agent_stream_retains_gateway_id_and_does_not_replay(client, monkeypatch):
    sent = []
    class BrokenStream(httpx.SyncByteStream):
        def __iter__(self):
            yield b'data: {"id":"upstream-id","choices":[{"delta":{"content":"partial"}}]}\n\n'
            raise httpx.ReadError('stream disconnected')
    def handle(request):
        sent.append(request)
        return httpx.Response(200, headers={'content-type': 'text/event-stream',
            'x-oneapi-request-id': 'bill-id'}, stream=BrokenStream())
    monkeypatch.setattr(provider, 'client', lambda cfg: httpx.Client(transport=httpx.MockTransport(handle)))
    cfg = {**provider.DEFAULT, 'protocol': 'openai', 'streaming': True}
    with provider.request_scope(cfg, 'fixture-key'):
        with pytest.raises(provider.ProviderError) as raised:
            provider_adapter._text_stream_transport('system', 'question', cfg)
    assert raised.value.unknown and len(sent) == 1
    assert raised.value.response_evidence['provider_request_id'] == 'bill-id'
    assert raised.value.response_evidence['sse_lines_blob']
