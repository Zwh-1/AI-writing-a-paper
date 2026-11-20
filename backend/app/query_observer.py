"""Opt-in SQL counts and latency without retaining SQL parameters or text."""
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock

_CURRENT=ContextVar('query_observation',default=None)


def record(kind,elapsed_ms=0):
    value=_CURRENT.get()
    if value is None:return
    with value['lock']:
        value['counts'][kind]=value['counts'].get(kind,0)+1
        value['elapsed_ms'][kind]=value['elapsed_ms'].get(kind,0.)+elapsed_ms


@contextmanager
def observe():
    value={'counts':{},'elapsed_ms':{},'lock':Lock()};token=_CURRENT.set(value)
    result={'counts':value['counts'],'elapsed_ms':value['elapsed_ms']}
    try:yield result
    finally:_CURRENT.reset(token)
