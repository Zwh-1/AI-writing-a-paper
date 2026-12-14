"""Durable logical intents and actual transport attempts, without replaying unknown work."""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib,time
import json
from . import db

_SCOPE=ContextVar('request_execution_scope',default=None)
_LOGICAL=ContextVar('request_logical_intent',default=None)


@contextmanager
def logical_scope(task=None,system=None,user=None):
    if _LOGICAL.get() is not None:
        yield
        return
    group={'id':None}
    if task:
        execution=db.one('SELECT work_cursor_blob FROM ai_task_execution WHERE task_id=?',(task['id'],))
        saved_cursor=db.loads((execution or {}).get('work_cursor_blob'),{})
        cursor=saved_cursor.get('retry',saved_cursor)
        if cursor.get('retry_intent'):
            expected=hashlib.sha256((system+'\n'+user).encode()).hexdigest()
            if expected==cursor.get('request_hash'):group['id']=cursor['retry_intent']
    token=_LOGICAL.set(group)
    try:
        yield
        if task and group.get('id'):
            execution=db.one('SELECT work_cursor_blob FROM ai_task_execution WHERE task_id=?',(task['id'],))
            cursor=db.loads((execution or {}).get('work_cursor_blob'),{})
            if cursor.get('retry',cursor).get('retry_intent')==group['id']:
                from .task_scheduling import update
                cursor.pop('retry',None)
                if 'retry_intent' in cursor:cursor={}
                update(task,work_cursor_blob=db.dumps(cursor),next_eligible_at=None)
    finally:_LOGICAL.reset(token)


def _event(state,kind,detail=None,attempt_id=None):
    db.execute('INSERT INTO request_execution_events(intent_id,attempt_id,event_type,detail,created_at) VALUES(?,?,?,?,?)',
               (state['id'],attempt_id,kind,db.dumps(detail or {}),db.now()))


@contextmanager
def scope(task,run_id,manifest,configuration,system,user,images=None,preflight=None):
    group=_LOGICAL.get()
    identity=(group or {}).get('id') or db.uid();stamp=db.now()
    state={'id':identity,'task':task,'run_id':run_id,'manifest':manifest,'cfg':configuration,
           'system':system,'user':user,'images':images,'preflight':preflight,'active':None,'last':None}
    if not group or group['id'] is None:
        db.execute('INSERT INTO request_intents VALUES(?,?,?,?,?,?,?,?,?,?)',(
            identity,task['project_id'],task['id'],run_id,task.get('attempt',0),
            manifest.get('writing_stage',manifest.get('stage',task['kind'])),
            hashlib.sha256((system+'\n'+user).encode()).hexdigest(),'prepared',stamp,stamp))
        if group is not None:group['id']=identity
    db.execute('INSERT INTO request_intent_runs VALUES(?,?)',(identity,run_id))
    if group is not None:group['latest_run_id']=run_id
    _event(state,'prepared')
    from .writing_stream import mark
    mark(state,'context_ready')
    token=_SCOPE.set(state)
    try:yield state
    finally:
        try:
            run=db.one('SELECT status,usage,cost,remote_id,manifest FROM generation_runs WHERE id=?',(run_id,))
            if run:
                status=run['status']
                terminal=('persisted' if status in ('completed','completed_invalid','manually_settled') else
                          'known_rejected' if status in ('rejected','failed_before_send') else 'outcome_unknown')
                # Unwinding earlier rejected retries must not replace the
                # final successful result of this same logical intent.
                if group is None or group.get('latest_run_id')==run_id:
                    db.execute("UPDATE request_intents SET state=?,updated_at=? WHERE id=? AND (state!='persisted' OR ?='persisted')",
                               (terminal,db.now(),identity,terminal))
                last=state['last']
                if last and terminal=='persisted':
                    meta=db.loads(run['manifest'],{})
                    from .provider_identity import effective
                    actual=effective({**run,'manifest':run['manifest'],'model':configuration.get('model'),
                                      'protocol':configuration.get('protocol')})['effective']
                    db.execute('UPDATE provider_attempts SET state=?,identity=?,usage=?,cost=?,remote_id=?,updated_at=? WHERE id=?',
                        ('persisted',db.dumps(actual),run['usage'],run['cost'],run['remote_id'],db.now(),last['id']))
                    _event(state,'persisted',{'generation_status':status},last['id'])
                else:_event(state,terminal,{'generation_status':status})
                if last and last.get('http_started') is not None:
                    from .writing_stream import measure
                    usage=db.loads(run['usage'],{}) or {}
                    if not isinstance(usage,dict):usage={}
                    measure(state,'response_persisted',last['http_started'],
                            input_tokens=usage.get('input_tokens'),output_tokens=usage.get('output_tokens'),
                            usage_source='provider' if usage.get('raw') else None,
                            stream_fallback=bool(last.get('requested_stream') and last.get('response_stream') is False),
                            error_phase=None if terminal=='persisted' else terminal)
                mark(state,'usage',{'status':status})
        finally:_SCOPE.reset(token)


@contextmanager
def attempt(endpoint_id=None):
    state=_SCOPE.get()
    if state is None or state['active'] is not None:
        yield
        return
    with db.transaction() as connection:
        ordinal=connection.execute('SELECT COALESCE(MAX(ordinal),0)+1 FROM provider_attempts WHERE intent_id=?',
                                   (state['id'],)).fetchone()[0]
        from . import provider
        route=(provider._REQUEST.get() or {}).get('route') or 'deepseek'
        used=connection.execute("SELECT COUNT(*) FROM request_execution_events WHERE intent_id=? AND event_type='attempt_prepared' AND COALESCE(json_extract(detail,'$.route'),'deepseek')=?",(state['id'],route)).fetchone()[0]
        maximum=min(5,int(state['cfg'].get('max_attempts',5)))
        if used>=maximum:
            error=provider.ProviderError('共同路线尝试额度已耗尽，恢复不会补充次数');error.failure_phase='attempt_budget_before_http';error.attempt_budget_exhausted=True;raise error
        value={'id':db.uid(),'ordinal':ordinal,'phase':'prepared'}
        stamp=db.now()
        connection.execute('INSERT INTO provider_attempts(id,intent_id,ordinal,endpoint_id,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
                           (value['id'],state['id'],ordinal,endpoint_id,'prepared',stamp,stamp))
        _event(state,'attempt_prepared',{'ordinal':ordinal,'endpoint_id':endpoint_id,'route':route},value['id'])
    state['active']=value;state['last']=value
    capacity_error=None
    try:
        yield value
    except Exception as error:
        capacity_error=error
        phase=getattr(error,'failure_phase',None)
        safe=(not getattr(error,'unknown',False) and getattr(error,'response_result',None) is None
              and (getattr(error,'safe_failure',False) or getattr(error,'fallback_allowed',False)
                   or getattr(error,'retryable',False) or phase in ('connect_before_http','policy_before_http','cancel_before_http')))
        evidence=getattr(error,'response_evidence',{}) or {}
        http_status=evidence.get('http_status')
        known_rejection=(not getattr(error,'unknown',False) and getattr(error,'response_result',None) is None
                         and type(http_status) is int and 400<=http_status<500)
        status=('outcome_unknown' if getattr(error,'unknown',False) else
                'response_received' if getattr(error,'response_result',None) is not None else
                'known_rejected' if safe or known_rejection or value['phase'] in ('prepared','reserved') else 'outcome_unknown')
        code=getattr(error,'code',type(error).__name__)
        db.execute('UPDATE provider_attempts SET state=?,error_code=?,updated_at=? WHERE id=?',
                   (status,str(code)[:100],db.now(),value['id']))
        _event(state,status,{'error_code':str(code)[:100],'failure_phase':phase},value['id'])
        raise
    else:
        db.execute('UPDATE provider_attempts SET state=?,updated_at=? WHERE id=?',('response_received',db.now(),value['id']))
    finally:
        from .writing_stream import measure,mark
        try:
            if value.get('last_content_at'):
                mark(state,'last_content',stamp=value['last_content_at'])
            mark(state,'attempt_finished',{'failed':capacity_error is not None})
            measure(state,'attempt_elapsed',value.get('http_started'),output_characters=value.get('characters'),
                    streamed=bool(value.get('content')),error_phase=value.get('phase') if capacity_error else None)
        except Exception:
            import logging
            logging.getLogger(__name__).warning('Attempt timing unavailable')
        capacity=value.get('capacity_context')
        try:
            if capacity:
                from .ai_runtime.admission import throttle
                evidence=getattr(capacity_error,'response_evidence',{}) or {}
                try:
                    if evidence.get('http_status')==429:
                        throttle(value.get('capacity_keys',()),getattr(capacity_error,'retry_after',None) or 1)
                finally:
                    capacity.__exit__(type(capacity_error) if capacity_error else None,capacity_error,None)
        finally:state['active']=None


def before_http(request,configuration,key):
    try:return _before_http(request,configuration,key)
    except Exception as error:
        state=_SCOPE.get();attempt=(state or {}).get('active')
        if attempt and attempt['phase'] not in ('send_started','response_received'):
            error.failure_phase='cancel_before_http' if isinstance(error,InterruptedError) else 'attempt_preflight_before_http'
        raise


def _before_http(request,configuration,key):
    state=_SCOPE.get()
    if state is None or request.method not in ('POST','PUT','PATCH'):return
    value=state['active']
    if value is None:return
    from .runtime_identity import assert_loaded_current
    assert_loaded_current()
    from .task_transitions import assert_current
    live=assert_current(state['task'])
    if live['status']!='running':raise InterruptedError('任务已让出或停止，未发送HTTP请求')
    from .task_scheduling import check_deadline
    check_deadline(state['task'])
    # The transport's frozen config and key are the actual endpoint identity.
    cfg=dict(configuration)
    try:body=json.loads(request.content)
    except (TypeError,ValueError):body={}
    if isinstance(body,dict) and isinstance(body.get('model'),str):cfg['model']=body['model']
    from .provider_health import assert_available
    assert_available(cfg,key)
    from .provider_health import assert_delivery_available
    assert_delivery_available(state['task'],cfg,key)
    from .provider_request import _PREPARED
    prepared=_PREPARED.get()
    if prepared is not None:
        from .ai_contracts import digest,canonical
        from .token_measurement import check
        from .context_receipts import save
        from .security import put_blob
        from .provider_capabilities import identity as capability_identity
        if (digest({'path':prepared.path,'body':body})!=prepared.wire_hash or
            prepared.endpoint_identity!=capability_identity(cfg,key) or not request.url.path.endswith(prepared.path.removeprefix('/v1'))):
            error=ValueError('实际请求与预检请求不一致，未发送请求');error.failure_phase='attempt_preflight_before_http';raise error
        measurement=check(prepared,cfg)
        receipt=save(state['task'],state['manifest'].get('writing_stage',state['task']['kind']),'wire_measurement',
            measurement.model_dump(),scope_key=value['id'])
        raw=canonical(prepared.model_dump()).encode()
        prepared_blob=put_blob(raw)
        from .context_runtime import seal
        try:value['context_bundle_id']=seal(state['task'],prepared,state['manifest'],value['id'],prepared_blob=prepared_blob)['bundle_id']
        except Exception as error:
            error.failure_phase='attempt_preflight_before_http';raise
        from .reading_context import record_delivery
        try:record_delivery(state['task'],prepared,state['manifest'],value['id'],prepared_blob)
        except Exception as error:
            error.failure_phase='attempt_preflight_before_http';raise
        db.execute('INSERT INTO provider_attempt_details(attempt_id,project_id,task_id,prepared_blob,prepared_hash,measurement_receipt_id,last_transport_activity_at) VALUES(?,?,?,?,?,?,?)',
            (value['id'],state['task']['project_id'],state['task']['id'],prepared_blob,hashlib.sha256(raw).hexdigest(),receipt,time.time()))
        execution_policy=db.one('SELECT task_deadline_at FROM ai_task_execution WHERE task_id=?',(state['task']['id'],))
        value['attempt_deadline']=min(time.time()+float(cfg.get('timeout_seconds',600)),
            (execution_policy or {}).get('task_deadline_at') or float('inf'))
    identity={name:cfg.get(name) for name in ('base_url','model','protocol','currency','provider_endpoint_id')}
    identity['credential_hash']=hashlib.sha256(str(key or '').encode()).hexdigest()
    db.execute('UPDATE provider_attempts SET identity=?,updated_at=? WHERE id=?',
               (db.dumps(identity),db.now(),value['id']))
    try:
        reserved=state['preflight'](cfg,key) if state['preflight'] else 0
    except Exception as error:
        error.failure_phase='attempt_preflight_before_http'
        raise
    from .ai_runtime.work_plan import CURRENT as cooperative_unit
    unit=cooperative_unit.get()
    if unit and unit.get('id'):
        from urllib.parse import urlsplit
        label=str(cfg.get('model',''))+' · '+str(urlsplit(cfg.get('base_url','')).hostname or '')
        db.execute("UPDATE work_units SET contract_json=json_set(contract_json,'$.implementation',?),updated_at=? WHERE id=?",(label,db.now(),unit['id']))
    value['phase']='reserved'
    db.execute('UPDATE provider_attempts SET identity=?,reserved=?,state=?,updated_at=? WHERE id=?',
               (db.dumps(identity),reserved,'reserved',db.now(),value['id']))
    _event(state,'reserved',{'reservation':reserved,'currency':cfg.get('currency')},value['id'])
    # Reserve capacity only after source/budget preflight, before any transport send.
    from .ai_runtime.admission import before_send
    tokens=0
    if cfg.get('tpm'):
        from .source_payload import token_upper_bound
        tokens=token_upper_bound(state['system'],state['user'],cfg=cfg)+int(cfg.get('max_output_tokens',8192))
    from .writing_stream import measure,mark
    value.update(model=cfg.get('model'),protocol=cfg.get('protocol'))
    mark(state,'admission')
    wait_started=time.perf_counter()
    capacity=before_send(state['task'],cfg,key,value['id'],tokens)
    if capacity:
        grant=capacity.__enter__();value['capacity_context']=capacity;value['capacity_keys']=grant.keys
        # Admission may wait: recheck changing permissions and cancellation immediately before send.
        assert_current(state['task']);check_deadline(state['task'])
        from .tasks import _validate_model_presend
        _validate_model_presend(state['task'],state['manifest'])
    measure(state,'resource_wait',wait_started)
    value['phase']='send_started'
    if value.get('context_bundle_id'):
        from .context_runtime import sent
        sent(state['task'],value['context_bundle_id'],run_id=state['run_id'])
    value['requested_stream']=bool(body.get('stream')) if isinstance(body,dict) else False
    mark(state,'send_started',{'stream':value['requested_stream']})
    value['http_started']=time.perf_counter()
    db.execute('UPDATE provider_attempts SET state=?,updated_at=? WHERE id=?',('send_started',db.now(),value['id']))
    db.execute('UPDATE request_intents SET state=?,updated_at=? WHERE id=?',('send_started',db.now(),state['id']))
    _event(state,'send_started',{'method':request.method,'request_sha256':hashlib.sha256(request.content).hexdigest()},value['id'])


def activity(semantic=False):
    state=_SCOPE.get()
    if state is None or state['active'] is None:return
    from .task_transitions import assert_current
    from .task_scheduling import check_deadline
    from .provider import ProviderError
    value=state['active'];now=time.time()
    try:
        assert_current(state['task']);check_deadline(state['task'])
        if now>=value.get('attempt_deadline',float('inf')):raise TimeoutError('实际请求总时限已到')
    except (InterruptedError,TimeoutError) as e:raise ProviderError(str(e)+'；远端执行仍可能继续',unknown=True) from e
    if now-value.get('activity_saved',0)>=1:
        db.execute('UPDATE provider_attempt_details SET last_transport_activity_at=? WHERE attempt_id=?',(now,value['id']))
        value['activity_saved']=now
    # SSE frame activity usually arrives immediately before its content delta.
    # Sharing one throttle silently hid all semantic progress behind keepalive.
    if semantic and now-value.get('semantic_saved',0)>=1:
        from .task_scheduling import semantic as progress
        progress(state['task'])
        value['semantic_saved']=now


def terminal(outcome):
    state=_SCOPE.get()
    if state is None or state['active'] is None:return
    from .ai_contracts import canonical
    from .security import put_blob
    raw=canonical(outcome).encode()
    db.execute('UPDATE provider_attempt_details SET terminal_blob=?,terminal_hash=?,last_transport_activity_at=? WHERE attempt_id=?',
        (put_blob(raw),hashlib.sha256(raw).hexdigest(),time.time(),state['active']['id']))


def response_received(response):
    from .provider import response_request_id
    state=_SCOPE.get()
    if state is None or state['active'] is None:return
    value=state['active'];value['phase']='response_received'
    if value.get('context_bundle_id'):
        db.execute("UPDATE context_bundles SET state='returned' WHERE id=? AND task_id=? AND state='sent'",(value['context_bundle_id'],state['task']['id']))
    if value.get('http_started') is not None:
        from .writing_stream import measure,mark
        value['response_stream']='text/event-stream' in response.headers.get('content-type','').lower()
        mark(state,'headers',{'stream':value['response_stream']})
        measure(state,'provider_response_headers',value['http_started'])
    _event(state,'response_received',{'http_status':response.status_code,
           'provider_request_id':response_request_id(response)},value['id'])


def archive_response_body(response):
    """Preserve received bytes even when JSON decoding or normalization fails."""
    state=_SCOPE.get()
    value=(state or {}).get('active') or (state or {}).get('last')
    if not value:return
    from .security import put_blob
    body=response.content
    _event(state,'response_body_archived',{'body_blob':put_blob(body),
        'http_status':response.status_code,'response_bytes':len(body),
        'response_sha256':hashlib.sha256(body).hexdigest()},value['id'])


@db.atomic
def recover_prepared_before_http(run_id):
    """Only a fenced, never-admitted transport attempt can release an unsent hold."""
    run=db.one('SELECT * FROM generation_runs WHERE id=?',(run_id,))
    if not run or run['status'] not in ('pending','sent','outcome_unknown'):return False
    task=db.one('SELECT status,attempt FROM tasks WHERE id=?',(run['task_id'],))
    meta=db.loads(run['manifest'],{})
    if not task or task['status']=='running' and task['attempt']<=meta.get('task_attempt',task['attempt']):return False
    intents=db.rows('SELECT i.* FROM request_intents i JOIN request_intent_runs r ON r.intent_id=i.id WHERE r.generation_run_id=?',(run_id,))
    if len(intents)!=1 or intents[0]['state']!='prepared':return False
    intent=intents[0]
    attempts=db.rows('SELECT * FROM provider_attempts WHERE intent_id=?',(intent['id'],))
    if not attempts or any(a['state']!='prepared' or db.loads(a['identity'],{}) or a['reserved'] or a['cost'] is not None or a['remote_id'] for a in attempts):return False
    events=db.rows('SELECT event_type FROM request_execution_events WHERE intent_id=?',(intent['id'],))
    if not events or any(e['event_type'] not in ('prepared','attempt_prepared') for e in events):return False
    if db.one('SELECT d.attempt_id FROM provider_attempt_details d JOIN provider_attempts a ON a.id=d.attempt_id WHERE a.intent_id=? LIMIT 1',(intent['id'],)):return False
    proof={'method':'fenced_prepared_transport_before_http','intent_id':intent['id'],
           'attempt_ids':[a['id'] for a in attempts],'http_request_sent':False,'cost_not_inferred':True}
    message='本地准备阶段中断，实际传输尚未开始；已保留准备证据，未产生模型请求'
    meta={**meta,'transport_failure':{'phase':'recovered_prepared_before_http',**proof}}
    db.execute("UPDATE generation_runs SET status='failed_before_send',cost=0,error=?,manifest=? WHERE id=?",(message,db.dumps(meta),run_id))
    db.execute("UPDATE request_intents SET state='known_rejected',updated_at=? WHERE id=?",(db.now(),intent['id']))
    for attempt in attempts:
        db.execute("UPDATE provider_attempts SET state='known_rejected',error_code='RECOVERED_PREPARED_BEFORE_HTTP',updated_at=? WHERE id=?",(db.now(),attempt['id']))
    db.execute('INSERT INTO request_execution_events(intent_id,event_type,detail,created_at) VALUES(?,?,?,?)',(intent['id'],'recovered_before_http',db.dumps(proof),db.now()))
    db.audit(run['project_id'],'prepared_request_recovered_before_http',{'run_id':run_id,**proof})
    return True
