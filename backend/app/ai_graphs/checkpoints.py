"""Bounded SQLite lock waits and serialized schema setup for parallel graphs."""
from contextlib import contextmanager
from pathlib import Path
import sqlite3,threading

_SETUP=threading.Lock()


@contextmanager
def saver(path):
    from langgraph.checkpoint.sqlite import SqliteSaver
    connection=sqlite3.connect(str(Path(path)),timeout=30,check_same_thread=False)
    try:
        connection.execute('PRAGMA busy_timeout=30000')
        checkpoint=SqliteSaver(connection)
        # Every saver has its own lock; schema mutations need one shared guard.
        # No provider work or graph invocation occurs under this guard.
        with _SETUP:
            checkpoint.setup();connection.commit()
        yield checkpoint
    finally:connection.close()
