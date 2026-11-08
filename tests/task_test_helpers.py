"""Claim a fixture task before exercising its synchronous dispatcher directly."""
import time
from app import db,tasks


def dispatch_claimed(task):
    with db.transaction():
        db.execute("UPDATE tasks SET status='running',attempt=MAX(1,attempt),lease_until=? WHERE id=? AND status='queued'",
            (time.time()+60,task['id']))
        live=db.one('SELECT status,attempt FROM tasks WHERE id=?',(task['id'],))
    return tasks.dispatch({**task,**live})
