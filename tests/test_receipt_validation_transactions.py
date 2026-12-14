from concurrent.futures import ThreadPoolExecutor
import pytest
from fastapi import HTTPException
from test_workbench import client,project
from app import db,tasks
from app.ai_runtime import receipts


def task_row(client):
    pid=project(client)
    task=tasks.enqueue(pid,'write_paper',{})
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],))
    return db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))


def test_sibling_writer_can_finish_during_receipt_validation(client):
    task=task_row(client);calls=[]
    def validate(output):
        assert not db.transaction_active()
        with ThreadPoolExecutor(1) as pool:
            pool.submit(db.set_setting,'receipt_writer_probe',True).result(timeout=2)
        calls.append(1)
    receipts.commit(task,'run','local_read','inputs',{'result':'read'},validate)
    assert calls
    assert receipts.load(task,'run','local_read','inputs',lambda _:None)=={'result':'read'}
    with pytest.raises(HTTPException) as e:receipts.load(task,'run','local_read','changed',lambda _:None)
    assert e.value.detail['code']=='AI_NODE_INPUT_CHANGED'


def test_input_change_during_validation_requires_another_pass(client):
    task=task_row(client);calls=[]
    def validate(output):
        assert not db.transaction_active();calls.append(1)
        if len(calls)==1:db.execute('UPDATE projects SET title=? WHERE id=?',('新题名',task['project_id']))
    receipts.commit(task,'run','read','inputs',{},validate)
    assert len(calls)==2
    assert db.one('SELECT COUNT(*) n FROM ai_node_receipts')['n']==1


def test_continuously_changing_inputs_do_not_publish_a_current_receipt(client):
    task=task_row(client);calls=[]
    def validate(output):
        calls.append(1)
        db.execute('UPDATE projects SET title=? WHERE id=?',(str(len(calls)),task['project_id']))
    with pytest.raises(HTTPException) as e:receipts.commit(task,'run','read','inputs',{},validate)
    assert e.value.detail['code']=='AI_NODE_INPUT_CHANGED'
    assert len(calls)==3 and not db.rows('SELECT * FROM ai_node_receipts')


def test_new_task_epoch_cannot_receive_a_late_receipt(client):
    task=task_row(client)
    def validate(output):db.execute('UPDATE tasks SET attempt=2 WHERE id=?',(task['id'],))
    with pytest.raises(InterruptedError):receipts.commit(task,'run','read','inputs',{},validate)
    assert not db.rows('SELECT * FROM ai_node_receipts')
