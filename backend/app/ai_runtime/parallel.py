"""Bounded independent checks, with isolated SQL sessions and provider scopes."""
from concurrent.futures import ThreadPoolExecutor, CancelledError, as_completed
from contextvars import ContextVar, copy_context
from threading import Event, BoundedSemaphore, Lock
from .. import db, provider
from .policy import frozen


_SCOPE = ContextVar('independent_check_scope', default=None)


def _scope(task):
    scope = _SCOPE.get()
    return scope if scope and scope['owner'] == (task['id'], task.get('attempt', 0)) else None


def register_run(task, run_id):
    """Only the live executor may exempt its own currently executing requests."""
    scope = _scope(task)
    if scope:
        with scope['lock']:
            scope['runs'].add(run_id)


def active_run_ids(task):
    scope = _scope(task)
    if not scope:
        return set()
    with scope['lock']:
        identities = tuple(scope['runs'])
    # A failed/unknown or unpriced completed response is never an exemption.
    return {row['id'] for row in db.rows(
        "SELECT id FROM generation_runs WHERE task_id=? AND project_id=? "
        "AND status IN ('pending','sent') AND json_extract(manifest,'$.task_attempt')=?",
        (task['id'], task['project_id'], task.get('attempt', 0))) if row['id'] in identities}


def run(task, operations, *, coordinators=False):
    maximum = frozen(task)['max_parallel_checks']
    limit = min(len(operations), maximum)
    # A shared attempt allowance or transaction must never be split across threads.
    if not operations:return {}
    if (limit <= 1 and _scope(task) is None or db._ACTIVE.get() is not None
            or provider._ATTEMPT_BUDGET.get() is not None):
        return {name: operation() for name, operation in operations.items()}

    scope = _scope(task)
    token = None
    if scope is None:
        scope = {'owner': (task['id'], task.get('attempt', 0)), 'stopped': Event(),
                 'slots': BoundedSemaphore(maximum), 'lock': Lock(), 'runs': set()}
        token = _SCOPE.set(scope)
    stopped = scope['stopped']
    def invoke(operation):
        if stopped.is_set():
            raise CancelledError()
        token = db._READ_SESSION.set(None)
        acquired = False
        try:
            # Semantic/discourse coordinators dispatch batches. Only leaves
            # occupy a slot, so nested pools cannot deadlock or multiply HTTPs.
            if not coordinators:
                while not scope['slots'].acquire(timeout=.1):
                    if stopped.is_set():raise CancelledError()
                acquired = True
            if stopped.is_set():raise CancelledError()
            with db.read_session():
                return operation()
        except BaseException:
            # Stop queued checks before the executor can start another request.
            stopped.set()
            raise
        finally:
            if acquired:scope['slots'].release()
            db._READ_SESSION.reset(token)

    try:
        return _execute(task, operations, limit, invoke)
    finally:
        if token is not None:_SCOPE.reset(token)


def _execute(task, operations, limit, invoke):
    with ThreadPoolExecutor(max_workers=limit, thread_name_prefix='ai-check') as executor:
        futures = {name: executor.submit(copy_context().run, invoke, operation)
                   for name, operation in operations.items()}
        results={};errors=[]
        names = {future: name for name, future in futures.items()}
        for future in as_completed(names):
            name = names[future]
            try:results[name]=future.result()
            except CancelledError:continue
            except BaseException as error:
                errors.append(error)
                for pending in futures.values():pending.cancel()
        if errors:
            # A schema failure must not hide another already-started request
            # whose remote outcome is unknown. All active futures are observed.
            unknown=next((error for error in errors if isinstance(error,provider.ProviderError) and error.unknown),None)
            if unknown:raise unknown
            from .receipts import unacknowledged_runs
            if unacknowledged_runs(task):
                raise provider.ProviderError('并行核验仍有未确认的远端请求，已保留原结果和费用预留',unknown=True) from errors[0]
            raise errors[0]
        return {name: results[name] for name in operations if name in results}
