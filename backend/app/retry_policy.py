"""A single cancellable wait shared by direct, pooled and streaming requests."""
import math
import random
import time
from email.utils import parsedate_to_datetime
from .ai_contracts.outcomes import RetryDecisionV1


def parse_retry_after(value, now=None):
    if value is None:return None
    try:delay=float(value)
    except (ValueError,TypeError):
        try:delay=parsedate_to_datetime(str(value)).timestamp()-(time.time() if now is None else now)
        except (ValueError,TypeError,OverflowError):return None
    return max(0.,delay) if math.isfinite(delay) else None


def decide(error, attempt=0, *, remaining=None, now=None, random_value=None):
    from . import provider
    remaining=provider.attempts_remaining() if remaining is None else remaining
    now=time.time() if now is None else now
    if remaining<=0 or not provider.safe_fallback_failure(error):
        return RetryDecisionV1(action='stop',failure_phase=getattr(error,'failure_phase',None),
            not_before=None,remaining=max(0,remaining),reason='unsafe_or_exhausted')
    lower=getattr(error,'retry_after',None)
    # Retry-After is a lower bound, never truncated by our backoff cap.
    delay=max(0.,lower) if lower is not None else (random.random() if random_value is None else random_value)*min(12.,2.**min(attempt+1,16))
    if getattr(error,'retry_wait_completed',False):delay=0.
    return RetryDecisionV1(action='retry',failure_phase=getattr(error,'failure_phase',None),
        not_before=now+delay,remaining=remaining,reason='retry_after' if lower is not None else 'full_jitter')


def wait_before_retry(error, attempt=0, *, ep=None, on_retry=None, clock=time.time, waiter=None):
    from . import provider,db
    from .task_transitions import assert_current
    from .task_scheduling import check_deadline
    choice=decide(error,attempt,now=clock())
    if choice.action=='stop':raise error
    snapshot=provider._REQUEST.get() or {}
    task=db.one('SELECT * FROM tasks WHERE id=?',(snapshot['task_id'],)) if snapshot.get('task_id') else None
    delay=max(0.,choice.not_before-clock())
    if on_retry:on_retry(attempt+1,delay,error)
    if waiter is None:
        from .tasks import STOP
        waiter=STOP.wait
    if task:
        check_deadline(task,not_before=choice.not_before)
        from .task_scheduling import update
        update(task,next_eligible_at=choice.not_before)
        from .task_scheduling import _UNIT,WorkUnitYield
        from .request_execution import _SCOPE
        scope=_SCOPE.get()
        if delay>1 and _UNIT.get() and scope and scope.get('last'):
            from .ai_contracts import canonical
            execution=db.one('SELECT work_cursor_blob FROM ai_task_execution WHERE task_id=?',(task['id'],))
            cursor=db.loads((execution or {}).get('work_cursor_blob'),{})
            cursor['retry']={'retry_intent':scope['id'],'request_hash':__import__('hashlib').sha256((scope['system']+'\n'+scope['user']).encode()).hexdigest(),
                    'not_before':choice.not_before}
            update(task,work_cursor_blob=canonical(cursor))
            raise WorkUnitYield(choice.not_before)
    try:
        while clock()<choice.not_before:
            if task:assert_current(task);check_deadline(task)
            if waiter(min(.5,max(0.,choice.not_before-clock()))):raise InterruptedError('任务进程正在停止')
    finally:
        if task:update(task,next_eligible_at=None)
    error.retry_wait_completed=True
    return choice
