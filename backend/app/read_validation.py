"""Reuse identical checks only in one synchronous batch, observing live writes."""
from contextlib import contextmanager
from contextvars import ContextVar
from threading import get_ident
from . import db

_BATCH = ContextVar('read_validation_batch', default=None)


@contextmanager
def scope():
    previous = _BATCH.get()
    if previous is not None and previous['owner'] == get_ident() and previous['database'] == db.DB_PATH:
        yield
        return
    with db.read_session():
        token = _BATCH.set({'owner': get_ident(), 'database': db.DB_PATH,
                           'stamp': None, 'values': {}})
        try:
            yield
        finally:
            _BATCH.reset(token)


def checked(key, loader):
    batch = _BATCH.get()
    if batch is None or batch['owner'] != get_ident() or batch['database'] != db.DB_PATH:
        return loader()
    before = db.read_change_stamp()
    if before is None:
        return loader()
    if batch['stamp'] != before:
        batch['values'].clear()
        batch['stamp'] = before
    if key in batch['values']:
        return batch['values'][key]
    value = loader()
    # Never retain a result across a concurrent commit or a lazy index write.
    if db.read_change_stamp() == before:
        batch['values'][key] = value
    return value
