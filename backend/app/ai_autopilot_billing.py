"""Autopilot accounting is a join barrier, never a worker-stop signal."""
from contextlib import contextmanager
from contextvars import ContextVar

_CURRENT=ContextVar('autopilot_billing_barrier',default=None)


@contextmanager
def after_workers(task):
    token=_CURRENT.set({'project_id':task['project_id'],'root_task_id':task['id']})
    try:yield
    finally:_CURRENT.reset(token)


def deferred(pid):
    current=_CURRENT.get()
    return bool(current and current['project_id']==pid)
