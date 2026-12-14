"""Bounded independent checks, with isolated SQL sessions and provider scopes."""
from concurrent.futures import ThreadPoolExecutor, CancelledError, as_completed, wait, FIRST_COMPLETED
from contextvars import ContextVar, copy_context
from contextlib import contextmanager
from copy import deepcopy
from threading import Event, BoundedSemaphore, Lock, get_ident
from .. import db, provider
from .policy import frozen


_SCOPE = ContextVar('independent_check_scope', default=None)
_HELD = ContextVar('independent_http_slot', default=None)


@contextmanager
def session(task):
    token=None
    if _scope(task) is None:
        maximum=frozen(task)['max_parallel_checks']
        token=_SCOPE.set({'owner':(task['id'],task.get('attempt',0)), 'stopped':Event(),
                         'slots':BoundedSemaphore(maximum),'lock':Lock(),'runs':set()})
    try:yield
    finally:
        if token is not None:_SCOPE.reset(token)


@contextmanager
def http_slot(task):
    scope=_scope(task)
    identity=(id(scope),get_ident())
    if not scope or _HELD.get()==identity:
        yield
        return
    while not scope['slots'].acquire(timeout=.1):
        if scope['stopped'].is_set():raise CancelledError()
    token=_HELD.set(identity)
    try:
        if scope['stopped'].is_set():raise CancelledError()
        yield
    finally:
        _HELD.reset(token);scope['slots'].release()


def _scope(task):
    scope = _SCOPE.get()
    identity=(task['id'],task.get('attempt',0))
    return scope if scope and (scope['owner']==identity or identity in scope.get('related',set())) else None


def register_run(task, run_id):
    """Only the live executor may exempt its own currently executing requests."""
    scope = _scope(task)
    if scope:
        with scope['lock']:
            scope['runs'].add(run_id)
            scope.setdefault('run_owners',{})[run_id]=(task['id'],task.get('attempt',0))


def active_run_ids(task):
    scope = _scope(task)
    if not scope:
        return set()
    with scope['lock']:
        identities=dict(scope.get('run_owners',{}))
    # Only requests registered in this live scope/epoch are exempt. Settled,
    # unknown, historical and superseded workers remain under expense policy.
    rows=db.rows("""SELECT g.id,g.task_id,t.attempt,t.status AS task_status,
        json_extract(g.manifest,'$.task_attempt') AS run_attempt FROM generation_runs g
        JOIN tasks t ON t.id=g.task_id WHERE g.project_id=? AND g.status IN ('pending','sent')""",(task['project_id'],))
    return {row['id'] for row in rows if row['task_status']=='running'
            and identities.get(row['id'])==(row['task_id'],row['attempt']) and row['run_attempt']==row['attempt']}


@contextmanager
def related_task(parent,child):
    """Explicitly share only a verified live parent's request slots and siblings."""
    scope=_scope(parent)
    if scope is None:
        yield
        return
    saved=db.one('SELECT project_id,status,attempt,payload FROM tasks WHERE id=?',(child['id'],))
    owner=db.one('SELECT status,attempt FROM tasks WHERE id=?',(parent['id'],))
    if (not saved or not owner or owner['status']!='running' or owner['attempt']!=parent.get('attempt',0)
            or saved['project_id']!=parent['project_id'] or saved['status']!='running'
            or saved['attempt']!=child.get('attempt',0)
            or db.loads(saved['payload'],{}).get('parent_task_id')!=parent['id']):
        raise InterruptedError('并发子任务与当前父任务身份不一致')
    identity=(child['id'],child.get('attempt',0))
    with scope['lock']:scope.setdefault('related',set()).add(identity)
    try:yield
    finally:
        with scope['lock']:scope['related'].discard(identity)


def run(task, operations, *, coordinators=False, on_result=None, serial_keys=None, maximum=None):
    """Publish each completed result on the caller, including healthy siblings
    observed while another operation fails. Callbacks must not dispatch HTTPs.
    """
    if serial_keys is not None:
        if set(serial_keys)!=set(operations):raise ValueError('Sequential lanes must cover every operation')
        for key in serial_keys.values():hash(key)
    ceiling = frozen(task)['max_parallel_checks']
    maximum = ceiling if maximum is None else min(ceiling,max(1,int(maximum)))
    limit = min(len(operations), maximum)
    # A shared attempt allowance or transaction must never be split across threads.
    if not operations:return {}
    if (limit <= 1 and _scope(task) is None or db.transaction_active()
            or provider._ATTEMPT_BUDGET.get() is not None):
        results={}
        for name,operation in operations.items():
            result=operation()
            if on_result:on_result(name,result)
            results[name]=result
        return results

    scope = _scope(task)
    token = None
    if scope is None:
        scope = {'owner': (task['id'], task.get('attempt', 0)), 'stopped': Event(),
                 'slots': BoundedSemaphore(maximum), 'lock': Lock(), 'runs': set()}
        token = _SCOPE.set(scope)
    # A handled error in one file's nested stage must not poison all sibling
    # coordinators. This invocation still stops its own queued operations.
    stopped = Event()
    def invoke(operation):
        if stopped.is_set():
            raise CancelledError()
        token = db.detach_read_session()
        acquired = False
        held_token=None
        request_token=provider._REQUEST.set(deepcopy(provider._REQUEST.get()))
        try:
            # Semantic/discourse coordinators dispatch batches. Only leaves
            # occupy a slot, so nested pools cannot deadlock or multiply HTTPs.
            if not coordinators:
                while not scope['slots'].acquire(timeout=.1):
                    if stopped.is_set():raise CancelledError()
                acquired = True
                held_token=_HELD.set((id(scope),get_ident()))
            if stopped.is_set():raise CancelledError()
            with db.read_session():
                return operation()
        except BaseException:
            # Stop queued checks before the executor can start another request.
            stopped.set()
            raise
        finally:
            if held_token is not None:_HELD.reset(held_token)
            if acquired:scope['slots'].release()
            provider._REQUEST.reset(request_token)
            db.restore_read_session(token)

    try:
        return _execute(task, operations, limit, invoke, on_result=on_result, stop=stopped.set,
                        serial_keys=serial_keys, is_stopped=stopped.is_set)
    finally:
        if token is not None:_SCOPE.reset(token)


def _execute(task, operations, limit, invoke, *, on_result=None, stop=None,
             serial_keys=None, is_stopped=None):
    if serial_keys is not None:
        return _execute_ordered(task,operations,limit,invoke,serial_keys,
                                on_result=on_result,stop=stop,is_stopped=is_stopped)
    with ThreadPoolExecutor(max_workers=limit, thread_name_prefix='ai-check') as executor:
        futures = {name: executor.submit(copy_context().run, invoke, operation)
                   for name, operation in operations.items()}
        results={};errors=[]
        names = {future: name for name, future in futures.items()}
        for future in as_completed(names):
            name = names[future]
            try:
                result=future.result()
                if on_result:on_result(name,result)
                results[name]=result
            except CancelledError:continue
            except BaseException as error:
                errors.append(error)
                if stop:stop()
                for pending in futures.values():pending.cancel()
        _raise_errors(task,errors)
        return {name: results[name] for name in operations if name in results}


def _raise_errors(task,errors):
    if not errors:return
    # Observe every in-flight result; unknown remote outcomes take priority.
    unknown=next((error for error in errors if isinstance(error,provider.ProviderError) and error.unknown),None)
    if unknown:raise unknown
    from .receipts import unacknowledged_runs
    if unacknowledged_runs(task,executing=active_run_ids(task)):
        raise provider.ProviderError('并行核验仍有未确认的远端请求，已保留原结果和费用预留',unknown=True) from errors[0]
    raise errors[0]


def _execute_ordered(task,operations,limit,invoke,serial_keys,*,on_result=None,stop=None,is_stopped=None):
    """Refill free workers without crossing a chapter's sequential stage fence."""
    remaining=list(operations);results={};errors=[];active_keys=set();pending={}
    with ThreadPoolExecutor(max_workers=limit,thread_name_prefix='ai-check') as executor:
        def dispatch():
            for name in list(remaining):
                if len(pending)>=limit or errors or (is_stopped and is_stopped()):break
                key=serial_keys[name]
                if key in active_keys:continue
                remaining.remove(name);active_keys.add(key)
                pending[executor.submit(copy_context().run,invoke,operations[name])]=name
        dispatch()
        while pending:
            completed,_=wait(tuple(pending),return_when=FIRST_COMPLETED)
            for future in completed:
                name=pending.pop(future);active_keys.remove(serial_keys[name])
                try:
                    result=future.result()
                    if on_result:on_result(name,result)
                    results[name]=result
                except CancelledError:continue
                except BaseException as error:
                    errors.append(error)
                    if stop:stop()
                    for other in pending:other.cancel()
            dispatch()
    _raise_errors(task,errors)
    return {name:results[name] for name in operations if name in results}
