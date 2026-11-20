"""One wire constructor for direct, pool, streaming and native agent calls."""
import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from .ai_contracts import digest
from .ai_contracts.request import PreparedAttemptV1

VERSION='provider.request.v1'
_PREPARED=ContextVar('prepared_attempt',default=None)


@contextmanager
def prepared_scope(value):
    token=_PREPARED.set(value)
    try:yield value
    finally:_PREPARED.reset(token)


def resolve_attempt_config(endpoint_config, frozen_config, options=None):
    from .provider import apply_request_options
    actual=apply_request_options(endpoint_config,options)
    for name in ('max_output_tokens','context_limit','timeout_seconds'):
        if frozen_config.get(name) is not None:actual[name]=min(actual.get(name,frozen_config[name]),frozen_config[name])
    for name in ('agent_transport','response_schema'):
        if name in frozen_config:actual[name]=frozen_config[name]
    if frozen_config.get('agent_transport'):
        for name in ('thinking_enabled','reasoning_effort','json_mode','reconcile_billing'):
            if name in frozen_config:actual[name]=frozen_config[name]
        text_stream=bool(frozen_config.get('agent_text_streaming') and frozen_config.get('streaming')
                         and actual.get('streaming') and actual['protocol']=='openai')
        actual.update(streaming=text_stream,agent_text_streaming=text_stream)
    return actual


def prepare(system,user,cfg,images=None,*,streaming=False,key=None):
    from .provider import ProviderError
    from .provider_capabilities import options
    choice,cap=options(cfg,key)
    protocol=cfg['protocol'];agent=bool(cfg.get('agent_transport'));images=images or []
    if protocol not in ('openai','responses') or not cfg.get('model') or 'gemini' in cfg['model'].lower():
        raise ProviderError('模型或协议不可用，请检查已配置的模型ID')
    if agent and images:raise ProviderError('原生调查请求不能附加隐式图像')
    frame=json.loads(user) if agent else {}
    if agent and not isinstance(frame,dict):raise ProviderError('调查消息必须是对象')
    history=frame.get('messages',[]);tools=frame.get('tools',[])
    if agent and streaming:
        text_only=(cfg.get('agent_text_streaming') and protocol=='openai' and not tools and 'items' not in frame
                   and isinstance(history,list) and bool(history) and all(isinstance(row,dict)
                       and row.get('role')!='tool' and not row.get('tool_calls') for row in history))
        if not text_only:raise ProviderError('原生工具和历史消息继续使用非流式协议；仅纯文本审查允许流式')
    limit=int(cfg['max_output_tokens'])
    if protocol=='responses':
        content=[{'type':'input_text','text':user}]+[{'type':'input_image','image_url':'data:'+i['mime']+';base64,'+i['data']} for i in images]
        body={'model':cfg['model'],'instructions':system,'input':(frame.get('items') or history) if agent else ([{'role':'user','content':content}] if not streaming or images else user),
              'max_output_tokens':limit,'store':False}
        if streaming:body['stream']=True
        if tools:body['tools']=[{'type':'function',**x['function']} for x in tools]
        if cfg.get('reasoning_effort'):body['reasoning']={'effort':cfg['reasoning_effort']}
        path='/v1/responses'
    else:
        content=user if not images else [{'type':'text','text':user}]+[{'type':'image_url','image_url':{'url':'data:'+i['mime']+';base64,'+i['data']}} for i in images]
        output_key='max_completion_tokens' if re.search(r'(?:^|/)gpt-(?:[5-9]|[1-9][0-9])',cfg['model'],re.I) else 'max_tokens'
        body={'model':cfg['model'],'messages':[{'role':'system','content':system},*(history if agent else [{'role':'user','content':content}])],output_key:limit,'stream':streaming}
        if streaming:body['stream_options']={'include_usage':True}
        if tools:body['tools']=tools
        elif cfg.get('json_mode'):body['response_format']={'type':'json_object'}
        if 'thinking_enabled' in cfg:body['thinking']={'type':'enabled' if cfg['thinking_enabled'] else 'disabled'}
        if cfg.get('reasoning_effort'):body['reasoning_effort']=cfg['reasoning_effort']
        path='/v1/chat/completions'
    response_schema=cfg.get('response_schema')
    if response_schema:
        if cap['capabilities']['strict_schema']['status']!='supported':
            raise ProviderError('实际端点尚未验证原生Schema能力')
        spec={'type':'json_schema','name':response_schema['name'],'schema':response_schema['schema'],'strict':True}
        if protocol=='responses':body['text']={'format':spec}
        else:body['response_format']={'type':'json_schema','json_schema':{k:v for k,v in spec.items() if k!='type'}}
    kind='agent' if agent else 'vision' if images else 'text'
    return PreparedAttemptV1(request_kind=kind,path=path,body=body,wire_hash=digest({'path':path,'body':body}),
        endpoint_identity=cap['identity'],capability_fingerprint=cap['fingerprint'],
        stage_limits={k:cfg[k] for k in ('max_output_tokens','context_limit','timeout_seconds',
            'connect_timeout_seconds','read_timeout_seconds','write_timeout_seconds','pool_timeout_seconds') if k in cfg},options=choice)
