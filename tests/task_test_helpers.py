"""Claim fixture tasks before exercising synchronous execution paths."""
from contextlib import contextmanager
import time
from app import db,tasks,task_transitions


@contextmanager
def claimed_task(task):
    with db.transaction():
        db.execute("UPDATE tasks SET status='running',attempt=MAX(1,attempt),lease_until=? WHERE id=? AND status='queued'",
            (time.time()+60,task['id']))
        live=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    if not live or live['status']!='running':
        raise AssertionError('fixture task could not be claimed')
    with task_transitions.ownership(live):
        yield live


def dispatch_claimed(task):
    with claimed_task(task) as live:
        return tasks.dispatch(live)
