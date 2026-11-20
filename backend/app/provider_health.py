"""Account-scoped cooldown based on actual failed transport attempts."""
from datetime import datetime, timezone
import time

from . import db
from .provider_capabilities import identity

WINDOW_SECONDS = 600
COOLDOWN_SECONDS = 60


def status(configuration, key, now=None):
    value=identity(configuration,key)
    return observe({**value,'credential_hash':value['credential_scope']},now)


def observe(scope, now=None):
    now=time.time() if now is None else now
    rows=db.rows("SELECT a.id,a.state,a.error_code,a.updated_at,MAX(CASE WHEN g.status='completed' THEN 1 ELSE 0 END) completed "
        "FROM provider_attempts a JOIN request_intent_runs r ON r.intent_id=a.intent_id "
        "JOIN generation_runs g ON g.id=r.generation_run_id "
        "WHERE json_extract(a.identity,'$.base_url')=? AND json_extract(a.identity,'$.model')=? "
        "AND json_extract(a.identity,'$.protocol')=? AND json_extract(a.identity,'$.credential_hash')=? "
        "GROUP BY a.id ORDER BY a.updated_at DESC,a.ordinal DESC LIMIT 20",
        (scope.get('base_url'),scope.get('model'),scope.get('protocol'),scope.get('credential_hash')))
    failed=[]
    for row in rows:
        age=now-datetime.fromisoformat(row['updated_at']).timestamp()
        if age>WINDOW_SECONDS:break
        if row['state']=='persisted' and row['completed']:break
        if row['state']=='outcome_unknown' and row['error_code'] in ('ProviderError','ReadTimeout','ReadError','RemoteProtocolError'):
            failed.append(row)
    until=(datetime.fromisoformat(failed[0]['updated_at']).timestamp()+COOLDOWN_SECONDS) if len(failed)>=2 else None
    return {'state':'cooldown' if until is not None and until>now else 'degraded' if failed else 'no_recent_transport_failure',
        'recent_unknown_failures':len(failed),'retry_after_seconds':max(0.,round(until-now,1)) if until else 0,
        'observed_at':datetime.fromtimestamp(now,timezone.utc).isoformat(),
        'scope':'same_endpoint_model_protocol_and_account','probe_sent':False,
        'availability_confirmed':False}


def assert_available(configuration,key):
    from .provider import ProviderError
    health=status(configuration,key)
    if health['state']=='cooldown':
        error=ProviderError('同一连接连续出现远端结果未知，正在冷却；原请求、正文和费用预留已保留，请稍后从检查点继续',
                            retry_after=health['retry_after_seconds'])
        error.code='PROVIDER_CIRCUIT_OPEN';error.failure_phase='policy_before_http'
        raise error


def delivery_admission(configuration,key,now=None):
    """Read actual account-scoped receipts; a model list is not a load probe."""
    now=time.time() if now is None else now
    scope=identity(configuration,key)
    rows=db.rows("SELECT a.id,g.status,g.usage,a.updated_at,"
        "json_extract(g.manifest,'$.request_options.max_output_tokens') output_limit,"
        "COALESCE(json_extract(g.manifest,'$.request_options.thinking_enabled'),"
        "json_extract(g.manifest,'$.provider_snapshot.thinking_enabled'),"
        "json_extract(g.manifest,'$.provider.thinking_enabled')) requested_thinking "
        "FROM provider_attempts a JOIN request_intent_runs r ON r.intent_id=a.intent_id "
        "JOIN generation_runs g ON g.id=r.generation_run_id "
        "WHERE json_extract(a.identity,'$.base_url')=? AND json_extract(a.identity,'$.model')=? "
        "AND json_extract(a.identity,'$.protocol')=? AND json_extract(a.identity,'$.credential_hash')=? "
        "ORDER BY a.updated_at DESC,a.ordinal DESC LIMIT 8",
        (scope['base_url'],scope['model'],scope['protocol'],scope['credential_scope']))
    violations=[];completed=0;large=0;seen=set()
    for row in rows:
        if row['id'] in seen:continue
        seen.add(row['id'])
        if now-datetime.fromisoformat(row['updated_at']).timestamp()>86400:continue
        if row['status']!='completed':continue
        completed+=1
        usage=db.loads(row['usage'],{}) or {};raw=usage.get('raw') or {}
        details=raw.get('completion_tokens_details') or raw.get('output_tokens_details') or {}
        reasoning=usage.get('reasoning_tokens') or details.get('reasoning_tokens') or raw.get('completion_thinking_tokens') or 0
        violation=((row['output_limit'] is not None and int(usage.get('output_tokens') or 0)>row['output_limit'])
                   or row['requested_thinking']==0 and reasoning>0)
        violations.append(bool(violation))
        if int(usage.get('input_tokens') or 0)>=8000 and int(usage.get('output_tokens') or 0)>=500:large+=1
    rejected=len(violations)>=2 and all(violations[:2])
    return {'state':'parameter_violation' if rejected else 'observed_load' if large else 'unverified_load',
        'can_send':not rejected,'observed_complete_requests':completed,
        'observed_large_requests':large,'recent_parameter_violations':sum(violations),
        'availability_guaranteed':False,'probe_sent':False,
        'scope':'same_endpoint_model_protocol_and_account','observed_at':now}


def assert_delivery_available(task,configuration,key):
    from .paper_delivery_policy import policy
    if not policy(task):return
    value=delivery_admission(configuration,key)
    if not value['can_send']:
        from .provider import ProviderError
        error=ProviderError('当前连接连续两次完成响应未遵守输出或思考限制，不适合继续一天模式；已保留原稿和费用记录')
        error.code='DELIVERY_PROVIDER_NOT_READY';error.failure_phase='policy_before_http'
        raise error
