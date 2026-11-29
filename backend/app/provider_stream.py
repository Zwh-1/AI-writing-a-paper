"""Shared SSE accumulator. Known terminal outcomes are durable and never replayed."""
import hashlib,json
import httpx
from . import provider,db,adapter


def frames(lines):
    from .request_execution import activity
    data=[];event=''
    for line in lines:
        activity()
        if line=='':
            if data:yield event,'\n'.join(data)
            data=[];event='';continue
        if line.startswith(':'):continue
        if line.startswith('event:'):event=line[6:].strip()
        if line.startswith('data:'):data.append(line[5:].lstrip())
    if data:yield event,'\n'.join(data)


def _generate(system,user,c,on_delta,on_response=lambda response:None,on_line=lambda line:None):
    from .official_api_policy import assert_allowed
    from .provider_request import prepare,prepared_scope
    from .request_execution import activity,terminal
    assert_allowed(c)
    prepared=prepare(system,user,c,streaming=True,key=(provider._REQUEST.get() or {}).get('key'))
    protocol=c['protocol'];path=prepared.path;body=prepared.body
    fragments=[];length=0;usage=None;remote_id=None;finish=None;response_received=False;last_event=None;terminal_event=None;warnings=[]
    with prepared_scope(prepared),provider.client(c) as connection:
        try:
            with connection.stream('POST',provider.endpoint(c['base_url'],path),headers=provider.headers(protocol),json=body) as response:
                response_received=True
                on_response(response)
                if response.status_code>=400:response.read();provider.response_error(response,'流式接口')
                if 'text/event-stream' not in response.headers.get('content-type',''):
                    response.read();result=provider.read_generation(response,c,path,body);result['streamed']=False
                    return result
                def observed_lines():
                    for line in response.iter_lines():
                        on_line(line)
                        yield line
                for event,raw in frames(observed_lines()):
                    if raw=='[DONE]':continue
                    try:data=json.loads(raw)
                    except ValueError as e:
                        if terminal_event is not None:warnings.append('malformed_event_after_terminal');break
                        raise provider.ProviderError('流式事件不是有效JSON，已保存此前片段',unknown=True) from e
                    if not isinstance(data,dict):
                        if terminal_event is not None:warnings.append('invalid_event_after_terminal');break
                        raise provider.ProviderError('流式事件不是对象',unknown=True)
                    previously_terminal=terminal_event is not None
                    last_event=data.get('type',event);delta=''
                    remote_id=data.get('id') or remote_id
                    if protocol=='responses':
                        info=data.get('response') or {}
                        remote_id=info.get('id',remote_id)
                        if info.get('usage') is not None:usage=info['usage']
                        if last_event=='response.output_text.delta':delta=data.get('delta','')
                        if last_event in ('response.completed','response.incomplete','response.failed','error'):
                            finish=last_event.removeprefix('response.');terminal_event=data
                            terminal({'terminal_status':finish,'remote_id':remote_id,'raw_usage':usage,'event':data})
                            if not fragments and not delta:
                                delta=''.join(p.get('text','') for item in info.get('output',[]) for p in item.get('content',[]) if p.get('type')=='output_text')
                    else:
                        for choice in data.get('choices',[]):
                            delta+=choice.get('delta',{}).get('content') or ''
                            if choice.get('finish_reason'):
                                if terminal_event is None:finish=choice['finish_reason'];terminal_event=data
                                elif finish!=choice['finish_reason']:warnings.append('conflicting_terminal_ignored')
                        if data.get('usage') is not None:usage=data['usage']
                        if data.get('error'):
                            if terminal_event is None:finish='error';terminal_event=data
                            else:warnings.append('error_after_terminal')
                        if terminal_event:terminal({'terminal_status':finish,'remote_id':remote_id,'raw_usage':usage,'event':terminal_event})
                    if delta:
                        if previously_terminal:warnings.append('delta_after_terminal_ignored');continue
                        length+=len(delta)
                        if length>2_000_000:raise provider.ProviderError('流式输出超过应用大小限制，片段已保留',unknown=True)
                        fragments.append(delta);on_delta(delta);activity(semantic=True)
                    if protocol=='responses' and terminal_event:break
        except (httpx.ConnectTimeout,httpx.ConnectError) as e:
            if terminal_event is not None:warnings.append('connection_error_after_terminal')
            elif response_received:raise provider.ProviderError('流响应后连接异常，远端执行情况未知',unknown=True) from e
            else:
                error=provider.ProviderError('建立HTTP流连接前失败，未发送模型请求。'+type(e).__name__,retryable=True)
                error.failure_phase='connect_before_http';error.transport_error_type=type(e).__name__
                raise error from e
        except httpx.RequestError as e:
            if terminal_event is None:raise provider.ProviderError('流连接中断，远端执行情况未知；片段已保存',unknown=True) from e
            warnings.append('connection_error_after_terminal')
    normalized=adapter.normalize_usage(usage or {},protocol)
    result={'streamed':True,'text':''.join(fragments),'usage':normalized,'cost':provider.usage_cost(c,normalized),'remote_id':remote_id,
        'response_evidence':{'provider_request_id':provider.response_request_id(response),'response_id':remote_id,'http_status':response.status_code,
            'received_at':db.now(),'usage_sha256':hashlib.sha256(db.dumps(normalized).encode()).hexdigest()},
        'stream_outcome':{'schema_version':'stream.outcome.v1','terminal_status':finish,'last_event':last_event,'raw_usage':usage,
            'result_known':terminal_event is not None,'wire_hash':prepared.wire_hash,'replay_allowed':False,'warnings':warnings},
        'request_hash':hashlib.sha256(db.dumps({'path':path,'body':body}).encode()).hexdigest(),
        'provider_snapshot':{name:c[name] for name in ('base_url','protocol','model')},'actual_provider_config':dict(c)}
    scoped=provider._REQUEST.get() or {}
    if scoped.get('key'):result['actual_provider_credential_hash']=adapter.credential_hash(scoped['key'])
    if terminal_event is None:raise provider.ProviderError('未收到完整完成事件，保留流式片段供恢复检查',unknown=True)
    if finish not in ('completed','stop'):
        message='模型未完整完成，已保存响应、终态和用量'
        detail=(terminal_event or {}).get('error')
        if detail:
            result['stream_outcome']['provider_error']=detail
            detail=detail.get('message') or detail.get('code') if isinstance(detail,dict) else detail
            if detail:message+='：'+provider.redact(str(detail))
        raise provider.ProviderError(message,response_result=result)
    if not fragments:raise provider.ProviderError('模型返回内容为空',response_result=result)
    return result


@provider.frozen_request
@provider.single_model_attempt
def generate(system,user,images=None,on_delta=lambda text:None):
    if images:raise provider.ProviderError('当前流式适配仅支持文本；图像请求请关闭流式开关后调用')
    return _generate(system,user,provider.config(),on_delta)


@provider.with_attempt_budget
def pool_generate(system,user,on_delta=lambda text:None):
    from . import deepseek_pool
    cfg=deepseek_pool.execution_config();snapshot=provider._REQUEST.get() or {}
    endpoints=[] if cfg['strategy'].get('mode')=='manual' or snapshot.get('config',{}).get('provider_endpoint_id') or snapshot.get('route') not in (None,'deepseek') else deepseek_pool.endpoints()
    if not endpoints:
        result=generate(system,user,on_delta=on_delta);result['pool_used']='legacy';return result
    strategy=cfg['strategy'];same_retry=int(strategy.get('retry_same_endpoint',2));last_error=None
    tried=[ep for ep in endpoints if deepseek_pool._healthy(ep)]
    with deepseek_pool.schedule(tried) as scheduled:
        for ep in scheduled:
            for attempt in range(same_retry+1):
                try:
                    with provider._model_attempt(ep.get('id')):result,endpoint,key=_stream_generate_once(system,user,on_delta,ep)
                    deepseek_pool.mark_success(ep.get('id'))
                    if strategy.get('mode')=='round_robin':deepseek_pool.rotate()
                    result.update(pool_used='pool',pool_endpoint=endpoint.get('name') or endpoint.get('id'),pool_attempt=attempt+1)
                    return result
                except provider.ProviderError as e:
                    last_error=e;kind=deepseek_pool.classify_error(e)
                    deepseek_pool.mark_failure(ep.get('id'),kind or 'unknown')
                    if e.unknown or e.response_result is not None or not provider.attempts_remaining():raise
                    if kind not in strategy.get('failover_on',[]):raise
                    from .retry_policy import wait_before_retry
                    wait_before_retry(e,attempt,ep=ep)
                    if not deepseek_pool._healthy(ep):break
            if strategy.get('mode')=='round_robin':deepseek_pool.rotate()
    if last_error:raise last_error
    raise provider.ProviderError('DeepSeek 多端点池没有可用的端点配置')


@provider.single_model_attempt
def _stream_generate_once(system,user,on_delta,ep):
    from . import deepseek_pool
    from .provider_request import resolve_attempt_config
    if ep is None:return generate(system,user,on_delta=on_delta),{'id':None,'name':'legacy'},provider.get_key()
    c=resolve_attempt_config(deepseek_pool._endpoint_to_provider(ep),provider.config());key=deepseek_pool.endpoint_key(ep)
    if not key:raise provider.ProviderError('端点密钥未配置，无法请求：'+ep.get('name',''))
    with provider.request_scope(c,key):return _generate(system,user,c,on_delta),ep,key
