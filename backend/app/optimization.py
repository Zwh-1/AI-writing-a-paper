"""Server-owned v2 strategy snapshots; absent snapshots remain legacy."""
from copy import deepcopy
from contextvars import ContextVar
from contextlib import contextmanager
from fastapi import HTTPException
from .ai_contracts import canonical

DEFAULT = {
    'version': 'paper.optimization.v2',
    'transport': {'contract': 'provider.request.v1', 'parameters': 'generation.options.v1'},
    'retry': {'policy': 'shared.retry.v1', 'max_attempts_primary': 5, 'max_attempts_backup': 5},
    'stream': {'contract': 'stream.outcome.v1'},
    'retrieval': {'strategy': 'channel_order_v2', 'candidate_per_channel': 30, 'rrf_k': 60},
    'rerank': {'strategy': 'matched_chunks_v1', 'max_chunks_per_unit': 3},
    'reading': {'strategy': 'question_scoped_v1', 'max_rounds': 6, 'max_tool_calls': 24},
    'tools': {'selection': 'task_catalog_v1', 'repair_feedback_limit': 1},
    'output': {'registry': 'stage.responses.v1'},
    'memory': {'strategy': 'task_relevant_v1', 'history_page_limit': 50},
    'tokens': {'policy': 'wire.measure.v1', 'unknown_model': 'legacy_bytes'},
    'assets': {'verification': 'disk.assets.v1'},
    'execution': {'scheduler': 'checkpoint_fair_v1', 'deadline_policy': 'task.deadline.v1'},
    'trace': {'schema': 'local.task.trace.v1'},
}
_OVERRIDE=ContextVar('optimization_experiment_override',default=None)
BASELINES={'retrieval':{'strategy':'legacy'},'rerank':{'strategy':'legacy'},'reading':{'strategy':'legacy'},
    'memory':{'strategy':'legacy'},'tokens':{'policy':'legacy_bytes'},'tools':{'selection':'legacy'}}


@contextmanager
def treatment(value):
    validate(value);token=_OVERRIDE.set(deepcopy(value))
    try:yield
    finally:_OVERRIDE.reset(token)


def selected():
    if _OVERRIDE.get() is not None:return deepcopy(_OVERRIDE.get())
    from . import db
    import sqlite3
    try:enabled=db.setting('optimization_enabled',False)
    except sqlite3.OperationalError as error:
        if 'no such table: settings' not in str(error):raise
        # Pure legacy capacity utilities also run before database bootstrap.
        enabled=False
    return snapshot() if enabled else None


def snapshot():
    return deepcopy(DEFAULT)


def validate(value):
    # v2 is a concrete strategy, not a client-programmable algorithm.
    candidates=[DEFAULT,*[{**deepcopy(DEFAULT),key:{**DEFAULT[key],**change}} for key,change in BASELINES.items()]]
    if canonical(value) not in [canonical(x) for x in candidates]:
        raise HTTPException(422, '优化策略必须使用服务端登记版本')
    return value


def for_task(task):
    from .ai_runtime.policy import frozen
    return frozen(task).get('optimization')


def current():
    from .task_transitions import active_owner
    from . import db
    owner = active_owner()
    return for_task(db.one('SELECT * FROM tasks WHERE id=?', (owner['id'],))) if owner else selected()


def enabled(key,task=None):
    value=for_task(task) if task else current()
    return bool(value and value.get(key)==DEFAULT[key])
