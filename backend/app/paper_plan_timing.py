"""Bound automatic work across resumes while excluding author waiting time."""
from contextvars import ContextVar
from contextlib import contextmanager
from time import monotonic
from . import db
from .writing_agent.common import fail
_CURRENT=ContextVar('paper_plan_active_clock',default=None)


def check():
    clock=_CURRENT.get()
    if not clock:return
    elapsed=clock['prior']+monotonic()-clock['start']
    clock['report']['elapsed_seconds']=round(elapsed,3)
    if elapsed>=clock['limit']:fail('PLAN_ACTIVE_TIME_LIMIT','自动规划已达到累计执行时间上限，已保留完成步骤；等待作者的时间不计入',409,elapsed_seconds=elapsed,limit_seconds=clock['limit'])


@contextmanager
def measure(task):
    body=db.loads(task['payload'],{});row=db.one('SELECT result FROM tasks WHERE id=?',(task['id'],))
    previous=db.loads((row or {}).get('result'),{}) or {}
    scope=body.get('planning_budget_scope_id')
    prior=db.setting('paper_plan_elapsed:'+scope,0) if scope else previous.get('planning_timing',{}).get('elapsed_seconds',0)
    report={'elapsed_seconds':prior,'budget_seconds':body.get('plan_timeout_seconds',7200),'scope':'automatic_execution_only','last_started_at':db.now()}
    token=_CURRENT.set({'prior':prior,'start':monotonic(),'limit':report['budget_seconds'],'report':report})
    try:
        check();yield report
    finally:
        clock=_CURRENT.get();report['elapsed_seconds']=round(prior+monotonic()-clock['start'],3)
        report['last_stopped_at']=db.now()
        with db.transaction():
            live=db.one('SELECT attempt,result FROM tasks WHERE id=?',(task['id'],))
            if live and live['attempt']==task.get('attempt',live['attempt']):
                result=db.loads(live['result'],{}) or {};result['planning_timing']=report
                db.execute('UPDATE tasks SET result=? WHERE id=? AND attempt=?',(db.dumps(result),task['id'],live['attempt']))
                if scope:db.set_setting('paper_plan_elapsed:'+scope,report['elapsed_seconds'])
        _CURRENT.reset(token)
