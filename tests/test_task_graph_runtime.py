from test_writing_agent import env
"""Regression coverage for the unified task graph and acceptance states."""
import hashlib
from app import db, tasks
from app.task_runtime import task_graph


def test_new_task_hash_is_final_frozen_payload_and_has_root_spec(env):
    task = tasks.enqueue(env['pid'], 'write', {'section_id': env['sid'], 'instruction': 'graph hash'})
    payload = db.loads(task['payload'], {})
    expected = hashlib.sha256(db.dumps({'kind': task['kind'], 'payload': payload}).encode()).hexdigest()
    assert task['input_hash'] == expected
    assert task['root_task_id'] == task['id']
    assert task['task_relation'] == 'root'
    spec = db.one('SELECT * FROM task_specs WHERE root_task_id=?', (task['id'],))
    assert spec and spec['input_hash'] == task_graph.normalize_spec(env['pid'], task['id'], db.loads(spec['spec_json'], {}))['input_hash']


def test_child_task_relation_and_required_aggregation(env):
    parent = tasks.enqueue(env['pid'], 'parse', {'file_id': 'parent-file'})
    child = task_graph.spawn(parent, 'knowledge_index', {}, relation='required', required=True)
    row = db.one('SELECT * FROM tasks WHERE id=?', (child['id'],))
    assert row['parent_task_id'] == parent['id']
    assert row['root_task_id'] == parent['id']
    relation = db.one('SELECT * FROM task_relations WHERE child_task_id=?', (child['id'],))
    assert relation['parent_task_id'] == parent['id'] and relation['required'] == 1
    db.execute("UPDATE tasks SET status='succeeded',execution_state='committed',acceptance_state='passed' WHERE id=?", (child['id'],))
    assert task_graph.aggregate_children(parent['id'])['state'] == 'succeeded'


def test_acceptance_classifier_blocks_pending_execution_and_false_passes():
    assert task_graph.classify_result('advanced_execute', {'exit_code': 0, 'human_interpretation': 'pending'}) == ('waiting_review', 'human_required')
    assert task_graph.classify_result('advanced_http_test', {'passed': False}) == ('incomplete', 'failed')
    assert task_graph.classify_result('knowledge_answer', {'human_approval_added': False}) == ('waiting_review', 'human_required')
    assert task_graph.classify_result('write', {'complete': False}) == ('incomplete', 'pending')
