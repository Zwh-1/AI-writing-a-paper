import importlib.util
from pathlib import Path
from test_workbench import client, project
from app import db

spec=importlib.util.spec_from_file_location('reload_queue_guard',Path(__file__).resolve().parents[1]/'scripts/runtime_reload_guard.py')
guard=importlib.util.module_from_spec(spec);spec.loader.exec_module(guard)


def test_queue_preserving_reload_never_allows_running_tasks_or_sent_requests(client):
    pid=project(client);tid=db.uid();stamp=db.now()
    db.execute('INSERT INTO tasks(id,project_id,kind,payload,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
        (tid,pid,'parse','{}','queued',stamp,stamp))
    data=db.DB_PATH.parent
    strict=guard.observe(data);allowed=guard.observe(data,True)
    assert not strict['can_reload'] and allowed['can_reload']
    assert allowed['queued_tasks']==1 and allowed['running_tasks']==0
    db.execute("UPDATE tasks SET payload=? WHERE id=?",('{"file_id":"changed"}',tid))
    assert guard.observe(data,True)['queue_hash']!=allowed['queue_hash']
    db.execute("UPDATE tasks SET status='running' WHERE id=?",(tid,))
    assert not guard.observe(data,True)['can_reload']
    db.execute("UPDATE tasks SET status='queued' WHERE id=?",(tid,))
    db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,created_at) VALUES(?,?,?,?,?,?,?,?)',
        (db.uid(),tid,pid,'sent','synthetic','openai','{}',stamp))
    assert not guard.observe(data,True)['can_reload']
