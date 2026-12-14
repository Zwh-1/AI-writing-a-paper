import importlib.util
from pathlib import Path
import sys
import pytest
from test_workbench import client,project,file
from app import db,tasks,research_records as store
from app.ai_runtime import admission

spec=importlib.util.spec_from_file_location('runtime_parser_checkpoint',Path(__file__).resolve().parents[1]/'scripts/runtime_parser_checkpoint.py')
checkpoint=importlib.util.module_from_spec(spec);spec.loader.exec_module(checkpoint)


def test_checkpoint_preserves_job_and_payload_without_releasing_remote_occupancy(client):
    pid=project(client);original=file(client,pid)
    task=tasks.enqueue(pid,'parse',{'file_id':original['id'],'advanced_parsing':True})
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],));task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    record=store.save(pid,'parse_result',{'task_id':task['id'],'provider':'surya-local','provider_fingerprint':store.digest(['surya-local','http://127.0.0.1:8769',None,original['sha256']]),'file_hash':original['sha256'],'job_id':'unchanged-job','phase':'processing','status':'processing'},None,original['id'])
    grant,_=admission._try(task,[('global:parsing',2),('parse-job:test',1),('parse-receipt:'+record['id'],1)])
    expected=checkpoint.inspect(db.DB_PATH.parent,verify_remote=False)
    checkpoint.checkpoint(db.DB_PATH.parent,expected)
    saved=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    assert saved['status']=='queued' and saved['payload']==task['payload'] and saved['attempt']==1
    assert checkpoint.inspect(db.DB_PATH.parent,verify_remote=False)==[]
    assert {row['state'] for row in db.rows('SELECT state FROM runtime_resource_leases WHERE lease_id=?',(grant.identity,))}=={'unknown'}
    assert db.loads(db.one('SELECT data FROM studio_records WHERE id=?',(record['id'],))['data'])['job_id']=='unchanged-job'
    with pytest.raises(RuntimeError):checkpoint.checkpoint(db.DB_PATH.parent,expected)


def test_paid_or_non_parser_active_task_blocks_checkpoint(client):
    pid=project(client);task=tasks.enqueue(pid,'materials_rules_autopilot',{})
    db.execute("UPDATE tasks SET status='running' WHERE id=?",(task['id'],))
    with pytest.raises(RuntimeError,match='不是可安全保存'):checkpoint.inspect(db.DB_PATH.parent,verify_remote=False)
