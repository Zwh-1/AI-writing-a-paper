"""An active-time allowance excludes queued and human-input waiting periods."""
import time
from .. import db


def start(task,run):
    used=float(run.get('active_seconds') or 0)
    run.update(_clock=time.monotonic(),_active_base=used,active_seconds=used)
    save(task,run,running=True)

def recover(task,run):
    """Account for a dead process before queueing can renew its heartbeat."""
    if not run.get('active_started_at'):return
    end=min(time.time(),float(task.get('heartbeat') or run['active_started_at']))
    used=float(run.get('active_seconds') or 0)+max(0,end-float(run['active_started_at']))
    db.execute('UPDATE deepagent_runs SET active_seconds=?,active_started_at=NULL WHERE id=? AND lease_epoch=? AND EXISTS(SELECT 1 FROM tasks WHERE id=? AND attempt=?)',(used,run['id'],run['lease_epoch'],task['id'],task['attempt']))
    run.update(active_seconds=used,active_started_at=None)


def elapsed(run):
    return float(run.get('_active_base',run.get('active_seconds') or 0))+max(0,time.monotonic()-run['_clock']) if '_clock' in run else float(run.get('active_seconds') or 0)


def remaining(run,policy):return max(0,float(policy['deadline_seconds'])-elapsed(run))


def save(task,run,*,running=False):
    used=elapsed(run)
    db.execute('UPDATE deepagent_runs SET active_seconds=?,active_started_at=? WHERE id=? AND lease_epoch=? AND EXISTS(SELECT 1 FROM tasks WHERE id=? AND attempt=?)',
        (used,time.time() if running else None,run['id'],task['attempt'],task['id'],task['attempt']))
    run['active_seconds']=used
