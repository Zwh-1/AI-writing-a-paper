from contextvars import ContextVar
from contextlib import contextmanager

_CURRENT=ContextVar('research_budget_scope',default=None)
def current():return _CURRENT.get() or {}
@contextmanager
def scope(run,operation):
    token=_CURRENT.set({'research_run_id':run['id'],'research_execution_id':operation['execution_id'],'research_operation_id':operation['id']})
    try:yield
    finally:_CURRENT.reset(token)
