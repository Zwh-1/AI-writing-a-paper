"""Real SQLite claims and queue lanes; no paid model calls."""
import threading,time
import pytest
from test_workbench import client,project  # noqa: F401
from app import db,tasks,task_scheduling


def wait(predicate,seconds=10):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        if predicate():return
        time.sleep(.01)
    assert predicate()


def test_long_background_does_not_block_independent_interactive_or_project(client,monkeypatch):
    monkeypatch.setenv('PAPER_TASK_WATCHDOG','0')
    a,b,c=[project(client,name) for name in ('long','other','interactive')]
    long=tasks.enqueue(a,'parse',{});same=tasks.enqueue(a,'parse',{'next':True})
    other=tasks.enqueue(b,'parse',{});interactive=tasks.enqueue(c,'studio',{'action':'chat','instruction':'fixture'})
    entered=threading.Event();release=threading.Event();starts=[];lock=threading.Lock()
    def dispatch(task):
        with lock:starts.append(task['id'])
        if task['id']==long['id']:entered.set();assert release.wait(10)
        return {'complete':True}
    monkeypatch.setattr(tasks,'dispatch',dispatch)
    thread=threading.Thread(target=tasks.run_forever,daemon=True);thread.start()
    try:
        assert entered.wait(10)
        wait(lambda:all(db.one('SELECT status FROM tasks WHERE id=?',(tid,))['status']=='succeeded'
                        for tid in (other['id'],interactive['id'])))
        assert db.one('SELECT status FROM tasks WHERE id=?',(same['id'],))['status']=='queued'
        assert same['id'] not in starts
        release.set();wait(lambda:db.one('SELECT status FROM tasks WHERE id=?',(same['id'],))['status']=='succeeded')
        assert len(starts)==len(set(starts))==4
    finally:
        release.set();tasks.STOP.set();thread.join(10)
    assert not thread.is_alive()


def test_claim_filters_are_atomic_and_global_tasks_stay_exclusive(client):
    a,b=project(client,'a'),project(client,'b')
    active=tasks.enqueue(a,'parse',{});db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(active['id'],))
    same=tasks.enqueue(a,'assistant_chat',{})
    independent=tasks.enqueue(b,'assistant_chat',{})
    global_job=tasks.enqueue(None,'backup',{})
    with db.transaction() as connection:
        assert task_scheduling.choose(connection,same['id'],task_class='interactive',project_exclusive=True) is None
        assert task_scheduling.choose(connection,independent['id'],task_class='interactive',project_exclusive=True)['id']==independent['id']
        assert task_scheduling.choose(connection,global_job['id'],project_exclusive=True) is None
    db.execute("UPDATE tasks SET status='succeeded' WHERE id=?",(active['id'],))
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(global_job['id'],))
    with db.transaction() as connection:assert task_scheduling.choose(connection,project_exclusive=True) is None


def test_draining_prevents_lane_claim_but_retains_queued_rows(client):
    pid=project(client);task=tasks.enqueue(pid,'parse',{})
    db.set_setting('runtime_drain',True)
    assert not tasks.run_one(task_class='background',project_exclusive=True)
    assert db.one('SELECT status,attempt FROM tasks WHERE id=?',(task['id'],))=={'status':'queued','attempt':0}


def test_local_queue_latency_comparison(client,monkeypatch):
    import ast,json,os
    from pathlib import Path
    out=Path('.runtime/async-runtime-20261127');source=(out/'source-before/backend/app/tasks.py').read_text('utf-8')
    tree=ast.parse(source);node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='run_forever')
    namespace=dict(vars(tasks));exec(compile(ast.Module(body=[node],type_ignores=[]),'before-queue-runtime','exec'),namespace)
    before=namespace['run_forever'];monkeypatch.setenv('PAPER_TASK_WATCHDOG','0');metrics={}
    for label,run in [('before',before),('after',tasks.run_forever)]:
        a,b=project(client,label+'-long'),project(client,label+'-short')
        long=tasks.enqueue(a,'parse',{});entered=threading.Event();began={}
        def dispatch(task):
            began[task['id']]=time.perf_counter()
            if task['id']==long['id']:entered.set();time.sleep(3.0)
            return {'complete':True}
        monkeypatch.setattr(tasks,'dispatch',dispatch);tasks.STOP.clear()
        thread=threading.Thread(target=run,daemon=True);thread.start()
        try:
            assert entered.wait(10)
            created=time.perf_counter();short=tasks.enqueue(b,'assistant_chat',{})
            wait(lambda:db.one('SELECT status FROM tasks WHERE id=?',(short['id'],))['status']=='succeeded')
            wait(lambda:db.one('SELECT status FROM tasks WHERE id=?',(long['id'],))['status']=='succeeded')
            metrics[label]={'short_start_wait_seconds':began[short['id']]-created,
                'overlaps_long_task':began[short['id']]<began[long['id']]+3.0}
        finally:tasks.STOP.set();thread.join(10)
        assert not thread.is_alive()
    target=os.environ.get('PAPER_QUEUE_BENCHMARK')
    if target:Path(target).write_text(json.dumps({'basis':'Real queue/SQLite claim code, two isolated projects, a controlled three-second local long task, no provider calls. Measures scheduling plus actual local admission overhead, not model acceleration.','results':metrics},indent=2),'utf-8')
    assert metrics['before']['overlaps_long_task'] is False
    assert metrics['after']['overlaps_long_task'] is True


def test_watchdog_tracks_stalled_sibling_while_other_project_keeps_progress(monkeypatch):
    from app import task_scheduling
    class WorkerExit(BaseException):pass
    class Stop:
        checks=0
        def wait(self,seconds):self.checks+=1
        def is_set(self):return self.checks>=3
    stop=Stop();audits=[]
    monkeypatch.setattr(tasks,'STOP',stop)
    monkeypatch.setattr(db,'setting',lambda *a:10)
    monkeypatch.setattr(db,'rows',lambda *a:[
        {'id':'healthy','attempt':1,'project_id':'a','kind':'parse','phase':str(stop.checks),'progress':5},
        {'id':'stalled','attempt':1,'project_id':'b','kind':'parse','phase':'fixed','progress':5}])
    monkeypatch.setattr(db,'one',lambda *a:{'at':None})
    monkeypatch.setattr(db,'execute',lambda *a:None)
    monkeypatch.setattr(db,'audit',lambda *a:audits.append(a))
    monkeypatch.setattr(task_scheduling,'activity_marker',lambda task:(None,None))
    monkeypatch.setattr(tasks.time,'time',lambda:100. if stop.checks<=1 else 120.)
    def exit(code):raise WorkerExit()
    monkeypatch.setattr(tasks,'exit_immediately',exit)
    with pytest.raises(WorkerExit):tasks.watchdog(interval=0)
    assert audits and audits[0][2]['task_id']=='stalled'


def test_idle_and_project_blocked_lanes_do_not_hash_the_checkout(client,monkeypatch):
    from app import runtime_identity
    calls=[]
    monkeypatch.setattr(runtime_identity,'assert_loaded_current',lambda:calls.append('hash'))
    assert tasks.run_one(task_class='background',project_exclusive=True) is False
    pid=project(client);running=tasks.enqueue(pid,'parse',{})
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(running['id'],))
    tasks.enqueue(pid,'parse',{'next':True})
    assert tasks.run_one(task_class='background',project_exclusive=True) is False
    assert calls==[]


def test_legacy_studio_chat_is_eligible_for_the_interactive_lane(client):
    pid=project(client);task=tasks.enqueue(pid,'studio',{'action':'chat'})
    db.execute('DELETE FROM ai_task_execution WHERE task_id=?',(task['id'],))
    assert task_scheduling.ready(task_class='interactive')
    assert not task_scheduling.ready(task_class='background')
    with db.transaction() as connection:
        assert task_scheduling.choose(connection,task_class='interactive',project_exclusive=True)['id']==task['id']
