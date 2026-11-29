"""Bounded read fanout and single-flight, without retaining permission decisions."""
from concurrent.futures import ThreadPoolExecutor,as_completed
from contextvars import ContextVar,copy_context
from copy import deepcopy
from threading import Lock,Event
import time
from .. import db,provider
from . import cooperation_policy,admission

_NESTED=ContextVar('read_fanout_active',default=False)
_FLIGHTS={};_LOCK=Lock()


def singleflight(key,operation,*,validate=None,timeout=600):
    key=(str(db.DB_PATH),key)
    with _LOCK:
        flight=_FLIGHTS.get(key);owner=flight is None
        if owner:flight={'event':Event()};_FLIGHTS[key]=flight
    if owner:
        try:flight['value']=operation()
        except BaseException as error:flight['error']=error
        finally:
            flight['event'].set()
            with _LOCK:_FLIGHTS.pop(key,None)
    elif not flight['event'].wait(timeout):raise TimeoutError('等待相同本地计算超时')
    if 'error' in flight:raise flight['error']
    if validate:validate()
    return deepcopy(flight['value'])


def run(pid,operations):
    from ..task_transitions import active_owner
    owner=active_owner();task=db.one('SELECT * FROM tasks WHERE id=?',(owner['id'],)) if owner and owner['project_id']==pid else None
    policy=cooperation_policy.for_task(task) if task else cooperation_policy.settings()
    serial=(not policy['enabled'] or len(operations)<=1 or _NESTED.get() or db.transaction_active() or provider._ATTEMPT_BUDGET.get() is not None)
    if serial:return {name:operation() for name,operation in operations.items()}
    from .. import security
    security.require_project(pid)
    maximum=cooperation_policy.limit(task,'retrieval') if task else policy['retrieval']
    def invoke(operation):
        token=db.detach_read_session();nested=_NESTED.set(True)
        request=provider._REQUEST.set(deepcopy(provider._REQUEST.get()))
        try:
            admission.check(task)
            with admission.slot(task,[('global:retrieval',policy['global_workers'])]):
                with db.read_session():return operation()
        finally:provider._REQUEST.reset(request);_NESTED.reset(nested);db.restore_read_session(token)
    result={};errors=[]
    with ThreadPoolExecutor(max_workers=maximum,thread_name_prefix='read-channel') as pool:
        futures={pool.submit(copy_context().run,invoke,operation):name for name,operation in operations.items()}
        for future in as_completed(futures):
            try:result[futures[future]]=future.result()
            except BaseException as error:
                errors.append(error)
                for sibling in futures:sibling.cancel()
    if errors:raise errors[0]
    security.require_project(pid)
    return {name:result[name] for name in operations}
