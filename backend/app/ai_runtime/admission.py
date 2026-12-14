"""Atomic capacity/rate admission with cross-process leases and unknown-outcome holds."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib, threading, time
from .. import db
from . import cooperation_policy

_HELD=ContextVar('cooperative_resource_lease',default=None)
_TASK=ContextVar('cooperative_task',default=None)

@dataclass
class Lease:
    identity: str
    keys: tuple
    task: dict | None
    borrowed: bool=False


def check(task):
    if not task:return
    row=db.one('SELECT attempt,status,cancel_requested FROM tasks WHERE id=?',(task['id'],))
    if row and (row['attempt']!=task.get('attempt',row['attempt']) or row['cancel_requested'] or row['status']=='cancelled'):
        raise InterruptedError('协同执行已取消或执行代次已变化')
    from ..task_scheduling import check_deadline
    check_deadline(task)


@contextmanager
def task_scope(task):
    token=_TASK.set(task)
    try:
        with cooperation_policy.scope(task):yield
    finally:_TASK.reset(token)


def reconcile(now=None):
    now=time.time() if now is None else now
    # A completed local coordinator does not consume remote capacity. Its unit
    # and request checkpoints still guard replay; only remote leases retain unknown holds.
    db.execute("UPDATE runtime_resource_leases SET state='released',updated_at=? WHERE state='unknown' AND attempt_id IS NULL AND (resource_key='global:work' OR resource_key GLOB 'project:*:work')",(now,))
    # A dead local worker cannot turn a sent/unknown remote request into spare capacity.
    db.execute("UPDATE runtime_resource_leases SET state='unknown',updated_at=? WHERE state='active' AND expires_at<? AND attempt_id IN (SELECT id FROM provider_attempts WHERE state IN ('send_started','outcome_unknown'))",(now,now))
    db.execute("UPDATE runtime_resource_leases SET state='unknown',updated_at=? WHERE state='active' AND expires_at<? AND lease_id IN (SELECT lease_id FROM runtime_resource_leases WHERE resource_key LIKE 'parse-job:%')",(now,now))
    db.execute("UPDATE runtime_resource_leases SET state='released',updated_at=? WHERE state='active' AND expires_at<?",(now,now))
    db.execute("UPDATE runtime_resource_leases SET state='released',updated_at=? WHERE state='unknown' AND attempt_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM provider_attempts a JOIN request_intent_runs ir ON ir.intent_id=a.intent_id JOIN generation_runs g ON g.id=ir.generation_run_id WHERE a.id=runtime_resource_leases.attempt_id AND g.status IN ('pending','sent','outcome_unknown'))",(now,))
    db.execute("UPDATE runtime_resource_leases SET state='released',updated_at=? WHERE state='unknown' AND lease_id IN (SELECT l.lease_id FROM runtime_resource_leases l JOIN studio_records r ON r.id=substr(l.resource_key,length('parse-receipt:')+1) WHERE l.resource_key LIKE 'parse-receipt:%' AND (json_extract(r.data,'$.status') IN ('completed','partial') OR json_extract(r.data,'$.phase') IN ('remote_completed','remote_failed','failed_before_submit')))",(now,))
    db.execute('DELETE FROM runtime_rate_events WHERE created_at<?',(now-60,))
    db.execute("DELETE FROM runtime_resource_leases WHERE state='released' AND updated_at<?",(now-86400,))


def _try(task,resources,*,unit_id=None,attempt_id=None,rates=(),tokens=0):
    now=time.time();resources=list(dict(resources).items())
    with db.transaction():
        check(task);reconcile(now)
        for key,capacity in resources:
            metric=db.one('SELECT blocked_until FROM runtime_resource_metrics WHERE resource_key=?',(key,))
            if metric and metric['blocked_until']>now:return None,'rate_limit'
            count=db.one("SELECT COUNT(*) AS n FROM runtime_resource_leases WHERE resource_key=? AND state IN ('active','unknown')",(key,))['n']
            if count>=capacity:return None,'capacity'
        for key,rpm,tpm in rates:
            if tpm and tokens>tpm:raise ValueError('单次请求预留Token超过账号TPM限额，未发送')
            value=db.one('SELECT COUNT(*) AS n,COALESCE(SUM(tokens),0) AS tokens FROM runtime_rate_events WHERE resource_key=? AND created_at>?',(key,now-60))
            metric=db.one('SELECT blocked_until FROM runtime_resource_metrics WHERE resource_key=?',(key,))
            if metric and metric['blocked_until']>now:return None,'rate_limit'
            if rpm and value['n']>=rpm or tpm and value['tokens']+tokens>tpm:return None,'rate_limit'
        identity=db.uid();ttl=cooperation_policy.for_task(task)['lease_seconds'] if task else cooperation_policy.settings()['lease_seconds']
        for key,_ in resources:
            db.execute('INSERT INTO runtime_resource_leases VALUES(?,?,?,?,?,?,?,?,?,?)',(identity,key,task.get('id') if task else None,(task or {}).get('attempt',0),unit_id,attempt_id,'active',now+ttl,now,now))
        for key,_,_ in rates:db.execute('INSERT INTO runtime_rate_events VALUES(?,?,?,?)',(db.uid(),key,tokens,now))
    return Lease(identity,tuple(key for key,_ in resources),task),None


def _waiting(unit_id,reason):
    if unit_id:
        row=db.one("SELECT json_extract(contract_json,'$.waiting_reason') AS reason FROM work_units WHERE id=?",(unit_id,))
        if row and row['reason']!=reason:db.execute("UPDATE work_units SET contract_json=json_set(contract_json,'$.waiting_reason',?),updated_at=? WHERE id=?",(reason,db.now(),unit_id))


def acquire(task,resources,*,unit_id=None,attempt_id=None,rates=(),tokens=0,timeout=None):
    if db.transaction_active():raise RuntimeError('资源等待不得持有SQLite写事务')
    held=_HELD.get();requested={key for key,_ in resources}
    ancestors=held[1] if held and held[0]==threading.get_ident() else []
    inherited={key for grant in ancestors for key in grant.keys}
    resources=[(key,limit) for key,limit in resources if key not in inherited]
    borrowed=not resources and bool(ancestors)
    policy=cooperation_policy.for_task(task) if task else cooperation_policy.settings()
    end=time.monotonic()+(policy['wait_seconds'] if timeout is None else timeout)
    reason=None
    while True:
        grant,new_reason=_try(task,resources,unit_id=unit_id,attempt_id=attempt_id,rates=rates,tokens=tokens)
        if grant:
            _waiting(unit_id,None)
            if borrowed:
                if attempt_id:
                    for parent in ancestors:bind_attempt(parent,attempt_id)
                return Lease(ancestors[-1].identity,tuple(requested),task,True)
            return grant
        if new_reason!=reason:_waiting(unit_id,new_reason);reason=new_reason
        if time.monotonic()>=end:
            _waiting(unit_id,'capacity_timeout')
            error=TimeoutError('等待协同执行容量或账号速率额度超时，未发送请求');error.failure_phase='policy_before_http';raise error
        check(task)
        from .. import tasks
        if tasks.STOP.wait(.05):raise InterruptedError('执行器正在停止，未开始新工作单元')


def bind_attempt(grant,attempt_id):
    db.execute("UPDATE runtime_resource_leases SET attempt_id=?,updated_at=? WHERE lease_id=? AND state='active'",(attempt_id,time.time(),grant.identity))


def release(grant,*,unknown=False,elapsed_ms=0,failed=False):
    if grant.borrowed:return
    now=time.time()
    with db.transaction():
        db.execute("UPDATE runtime_resource_leases SET state=?,updated_at=? WHERE lease_id=? AND state='active'",('unknown' if unknown else 'released',now,grant.identity))
        if unknown:
            db.execute("UPDATE runtime_resource_leases SET state='released',updated_at=? WHERE lease_id=? AND state='unknown' AND attempt_id IS NULL AND (resource_key='global:work' OR resource_key GLOB 'project:*:work')",(now,grant.identity))
        for key in grant.keys:
            db.execute('INSERT INTO runtime_resource_metrics(resource_key,completed,failed,latency_ms,updated_at) VALUES(?,?,?,?,?) ON CONFLICT(resource_key) DO UPDATE SET completed=completed+excluded.completed,failed=failed+excluded.failed,latency_ms=CASE WHEN latency_ms=0 THEN excluded.latency_ms ELSE .8*latency_ms+.2*excluded.latency_ms END,updated_at=excluded.updated_at',(key,int(not failed),int(failed),elapsed_ms,now))


def throttle(keys,seconds):
    try:seconds=float(seconds)
    except (ValueError,TypeError):seconds=1
    until=time.time()+max(0,min(seconds,3600))
    with db.transaction():
        for key in keys:db.execute('INSERT INTO runtime_resource_metrics(resource_key,blocked_until,updated_at) VALUES(?,?,?) ON CONFLICT(resource_key) DO UPDATE SET blocked_until=MAX(blocked_until,excluded.blocked_until),updated_at=excluded.updated_at',(key,until,time.time()))


@contextmanager
def holding(grant):
    previous=_HELD.get();ancestors=previous[1] if previous and previous[0]==threading.get_ident() else []
    token=_HELD.set((threading.get_ident(),ancestors+[grant]));stopped=threading.Event();database=db.DB_PATH;started=time.perf_counter()
    ttl=(cooperation_policy.for_task(grant.task) if grant.task else cooperation_policy.settings())['lease_seconds']
    def heartbeat():
        while not stopped.wait(max(1,ttl/3)):
            if db.DB_PATH!=database:return
            try:db.execute("UPDATE runtime_resource_leases SET expires_at=?,updated_at=? WHERE lease_id=? AND state='active'",(time.time()+ttl,time.time(),grant.identity))
            except Exception:continue
    thread=None
    if not grant.borrowed and grant.keys:
        thread=threading.Thread(target=heartbeat,name='resource-lease',daemon=True);thread.start()
    error=None
    try:yield grant
    except BaseException as caught:error=caught;raise
    finally:
        stopped.set()
        if thread:thread.join(timeout=1)
        _HELD.reset(token)
        release(grant,unknown=bool(getattr(error,'unknown',False)),failed=error is not None,elapsed_ms=(time.perf_counter()-started)*1000)


@contextmanager
def slot(task,resources,**kwargs):
    grant=acquire(task,resources,**kwargs)
    with holding(grant):yield grant


def work_resources(task,capability):
    policy=cooperation_policy.for_task(task) if task else cooperation_policy.settings()
    return [('global:work',policy['global_workers']),('project:'+str((task or {}).get('project_id'))+':work',policy['project_workers'])] if capability!='retrieval' else [('global:retrieval',policy['global_workers'])]


def account_key(cfg,key):
    from urllib.parse import urlsplit
    explicit=cfg.get('resource_group')
    value=['explicit',explicit] if explicit else [urlsplit(cfg.get('base_url','')).netloc.lower(),hashlib.sha256(str(key or '').encode()).hexdigest()]
    return 'account:'+hashlib.sha256(db.dumps(value).encode()).hexdigest()


def endpoint_key(cfg):
    from ..adapter import normalize_base_url
    return 'endpoint:'+hashlib.sha256(db.dumps([normalize_base_url(cfg.get('base_url','')),cfg.get('protocol'),cfg.get('model')]).encode()).hexdigest()


def model_resources(task,cfg,key):
    policy=cooperation_policy.for_task(task);account=account_key(cfg,key);endpoint=endpoint_key(cfg)
    limits=policy.get('resource_limits',{})
    account_limit=min(int(cfg.get('account_concurrency',policy['account_workers'])),limits.get(account,{}).get('concurrency',policy['account_workers']))
    endpoint_limit=min(int(cfg.get('max_concurrency',policy['account_workers'])),limits.get(endpoint,{}).get('concurrency',policy['account_workers']))
    return [('global:model',policy['model_workers']),('project:'+str(task['project_id'])+':model',policy['project_workers']),
            (account,account_limit),(endpoint,endpoint_limit)]


def model_rates(cfg,key):
    task=_TASK.get();limits=cooperation_policy.for_task(task).get('resource_limits',{}).get(account_key(cfg,key),{})
    return [(account_key(cfg,key),limits.get('rpm',int(cfg.get('rpm',0))),limits.get('tpm',int(cfg.get('tpm',0))))]


def before_send(task,cfg,key,attempt_id,tokens):
    if not cooperation_policy.for_task(task)['enabled']:return None
    return slot(task,model_resources(task,cfg,key),attempt_id=attempt_id,rates=model_rates(cfg,key),tokens=tokens)


def resume_parser_lease(task,context_key,unit_id=None):
    """Transfer an unknown job's occupancy to a fresh fenced polling lease."""
    with db.transaction():
        check(task)
        row=db.one("SELECT lease_id FROM runtime_resource_leases WHERE resource_key=? AND state='unknown'",(context_key,))
        if not row:return None
        keys=tuple(item['resource_key'] for item in db.rows('SELECT resource_key FROM runtime_resource_leases WHERE lease_id=?',(row['lease_id'],)))
        now=time.time();ttl=cooperation_policy.for_task(task)['lease_seconds'];identity=db.uid()
        db.execute("UPDATE runtime_resource_leases SET state='released',updated_at=? WHERE lease_id=?",(now,row['lease_id']))
        for key in keys:db.execute('INSERT INTO runtime_resource_leases VALUES(?,?,?,?,?,?,?,?,?,?)',(identity,key,task['id'],task.get('attempt',0),unit_id,None,'active',now+ttl,now,now))
        return Lease(identity,keys,task)


def assert_held():
    held=_HELD.get()
    if not held or held[0]!=threading.get_ident():return
    for grant in held[1]:
        if grant.borrowed:continue
        rows=db.rows('SELECT state,expires_at FROM runtime_resource_leases WHERE lease_id=?',(grant.identity,))
        if rows and any(row['state']!='active' or row['expires_at']<time.time() for row in rows):
            raise InterruptedError('执行容量租约已失效，未发送新的解析请求')


def bind_parser_receipt(record_id):
    held=_HELD.get()
    if not held or held[0]!=threading.get_ident():return
    grant=next((grant for grant in reversed(held[1]) if any(key.startswith('parse-job:') for key in grant.keys)),None)
    if not grant:return
    marker='parse-receipt:'+record_id
    if marker in grant.keys:return
    with db.transaction():
        row=db.one("SELECT * FROM runtime_resource_leases WHERE lease_id=? AND state='active' LIMIT 1",(grant.identity,))
        if not row:raise InterruptedError('解析容量租约已变化，未提交新的解析请求')
        db.execute('INSERT OR IGNORE INTO runtime_resource_leases VALUES(?,?,?,?,?,?,?,?,?,?)',(grant.identity,marker,row['task_id'],row['task_epoch'],row['unit_id'],None,'active',row['expires_at'],row['created_at'],time.time()))
    grant.keys=(*grant.keys,marker)
