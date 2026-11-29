"""API envelope failures retain their actual response, never a fabricated result."""
from contextlib import nullcontext
from types import SimpleNamespace
import json
import httpx
import pytest
from app import provider,security,official_api_policy,provider_request
from app.writing_agent import provider_adapter


def transport(monkeypatch,tmp_path,response):
    (tmp_path/'objects').mkdir()
    monkeypatch.setattr(security,'DATA',tmp_path)
    monkeypatch.setattr(official_api_policy,'assert_allowed',lambda cfg:None)
    monkeypatch.setattr(provider_request,'prepare',lambda *a,**k:SimpleNamespace(path='chat/completions',body={},wire_hash='fixture-prepared-wire'))
    monkeypatch.setattr(provider_request,'prepared_scope',lambda prepared:nullcontext())
    monkeypatch.setattr(provider,'headers',lambda protocol:{'Content-Type':'application/json'})
    class Client:
        def post(self,*args,**kwargs):return response
    monkeypatch.setattr(provider,'client',lambda cfg:nullcontext(Client()))
    cfg={**provider.DEFAULT,'base_url':'https://example.test','model':'deepseek-test',
         'input_price':1.,'output_price':4.}
    return provider_adapter.transport('system','request',cfg)


def test_non_json_api_response_remains_unknown_and_preserves_original_bytes(monkeypatch,tmp_path):
    raw=b'<html>upstream response interrupted</html>'
    response=httpx.Response(200,content=raw,headers={'content-type':'text/html','x-request-id':'request-123'})
    with pytest.raises(provider.ProviderError) as raised:
        transport(monkeypatch,tmp_path,response)
    error=raised.value
    assert error.unknown and error.response_result is None and not error.retryable
    evidence=error.response_evidence
    assert evidence['http_status']==200 and evidence['content_type']=='text/html'
    assert evidence['provider_request_id']=='request-123' and evidence['response_bytes']==len(raw)
    assert security.safe_object(evidence['raw_response_blob']).read_bytes()==raw


def test_valid_api_envelope_with_invalid_model_json_is_not_a_transport_unknown(monkeypatch,tmp_path):
    response=httpx.Response(200,json={'id':'response','model':'deepseek-test',
        'choices':[{'message':{'content':'not valid reviewer JSON'},'finish_reason':'stop'}],
        'usage':{'prompt_tokens':3,'completion_tokens':2,'total_tokens':5}})
    result=transport(monkeypatch,tmp_path,response)
    assert json.loads(result['text'])['text']=='not valid reviewer JSON'
    assert result['usage']['input_tokens']==3 and result['usage']['output_tokens']==2
    assert result['cost'] is not None and result['remote_id']=='response'
    assert 'raw_response_blob' not in result['response_evidence']


@pytest.mark.parametrize('finish', ['length', 'MAX_TOKENS', 'incomplete'])
def test_incomplete_response_preserves_usage_and_billing_evidence(monkeypatch, tmp_path, finish):
    partial='{"read_units":['
    response=httpx.Response(200,json={'id':'truncated-response','model':'deepseek-test',
        'choices':[{'message':{'content':partial},'finish_reason':finish}],
        'usage':{'prompt_tokens':37,'completion_tokens':6144,'total_tokens':6181}},
        headers={'x-request-id':'request-truncated'})
    with pytest.raises(provider.ProviderError) as raised:
        transport(monkeypatch,tmp_path,response)
    error=raised.value
    assert not error.unknown and not error.retryable
    result=error.response_result
    assert json.loads(result['text'])['text']==partial
    assert json.loads(result['text'])['finish']==finish
    assert result['usage']['input_tokens']==37 and result['usage']['output_tokens']==6144
    assert result['cost']==pytest.approx((37+6144*4)/1000000)
    assert result['remote_id']=='truncated-response'
    assert result['response_evidence']['provider_request_id']=='request-truncated'
    assert result['completion_evidence']=={'terminal_status':finish,'result_known':False,
        'wire_hash':'fixture-prepared-wire'}
    assert '费用预算耗尽' not in str(error) and '生成预算耗尽' not in str(error)
