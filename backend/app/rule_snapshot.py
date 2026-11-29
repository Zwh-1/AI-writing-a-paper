"""Short WAL read snapshots for rule decisions, never held across model I/O."""
from contextlib import contextmanager
from . import db

@contextmanager
def read_snapshot():
    if db.active_transaction() is not None:
        yield;return
    with db.read_session():
        connection=db._read_connection()
        nested=connection.in_transaction
        if not nested:connection.execute('BEGIN')
        try:yield
        finally:
            if not nested and connection.in_transaction:connection.rollback()
