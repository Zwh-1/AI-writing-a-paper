"""A historical stop reason is not a fresh permission result or queued work."""
import pytest
from fastapi import HTTPException
from app import db, documents, security, paper_recovery
from app.writing_agent import provenance
from test_workbench import client
from test_paper_writing import manuscript, launch


def stopped(env):
    task = launch(env).json()
    db.execute("UPDATE tasks SET status='failed',error=? WHERE id=?",
               ("{'code': 'SOURCE_ACCESS_REVOKED', 'message': '旧来源错误'}", task['id']))
    return task['id'], f"/api/v1/projects/{env['pid']}/paper-writing/{task['id']}"


def test_read_only_preflight_distinguishes_historical_error_from_current_checks(manuscript):
    tid, path = stopped(manuscript)
    before = db.one('SELECT * FROM tasks WHERE id=?', (tid,))
    ledger = db.rows('SELECT * FROM generation_runs')
    response = manuscript['client'].get(path + '/resume-preflight')
    assert response.status_code == 200, response.text
    value = response.json()
    assert value['can_resume'] and value['blockers'] == []
    assert value['stop_reason']['message'] == '旧来源错误'
    assert value['stop_reason']['code'] == 'SOURCE_ACCESS_REVOKED'
    assert not value['task_queued'] and value['model_requests_sent'] == 0
    assert db.one('SELECT * FROM tasks WHERE id=?', (tid,)) == before
    assert db.rows('SELECT * FROM generation_runs') == ledger
    assert not manuscript['calls']


def test_current_input_change_blocks_resume_preflight(manuscript):
    tid, path = stopped(manuscript)
    db.execute('UPDATE projects SET title=? WHERE id=?', ('新研究主题', manuscript['pid']))
    value = manuscript['client'].get(path + '/resume-preflight').json()
    assert not value['can_resume']
    assert value['blockers'][0]['code'] == 'PAPER_INPUT_CHANGED'
    assert db.one('SELECT status FROM tasks WHERE id=?', (tid,))['status'] == 'failed'


def test_real_permission_gate_is_rechecked_by_preflight_and_resume(manuscript, monkeypatch):
    section = security.require_section(manuscript['sections'][0]['id'])
    revision = documents.save(section, documents.text_document('现有摘要'), None)
    tid, path = stopped(manuscript)
    checked = []
    def denied(pid, rid):
        checked.append(rid)
        raise HTTPException(403, {'code': 'SOURCE_ACCESS_REVOKED', 'message': '原件仅限本地'})
    monkeypatch.setattr(provenance, 'revision_permissions', denied)
    value = manuscript['client'].get(path + '/resume-preflight').json()
    assert not value['can_resume'] and value['blockers'][0]['message'] == '原件仅限本地'
    response = manuscript['client'].post(path + '/resume', json={})
    assert response.status_code == 403
    assert checked == [revision['id'], revision['id']]
    assert db.one('SELECT status FROM tasks WHERE id=?', (tid,))['status'] == 'failed'
    assert not manuscript['calls'] and not db.rows('SELECT id FROM generation_runs')


def test_running_task_is_not_presented_as_resumable(manuscript):
    task = launch(manuscript).json()
    value = manuscript['client'].get(f"/api/v1/projects/{manuscript['pid']}/paper-writing/{task['id']}/resume-preflight").json()
    assert not value['can_resume'] and value['blockers'][0]['code'] == 'PAPER_NOT_STOPPED'


def test_independent_generation_checks_no_unused_existing_revisions(monkeypatch):
    monkeypatch.setattr(provenance, 'revision_permissions', lambda *a: pytest.fail('unused manuscript checked'))
    task = {'project_id': 'project', 'payload': db.dumps({'independent_regeneration': True,
            'snapshot': {'sections': [{'id': 's', 'current_revision_id': 'r'}]}})}
    assert paper_recovery.validate_sources(task) == []


@pytest.mark.parametrize('value, message', [
    ('{"code":"FAIL","message":"JSON 原因"}', 'JSON 原因'),
    ("{'code': 'FAIL', 'message': '历史原因'}", '历史原因'),
    ('普通停止原因', '普通停止原因'),
    ("__import__('os').system('echo forbidden')", "__import__('os').system('echo forbidden')"),
])
def test_legacy_reason_is_read_without_executing_code(value, message):
    assert paper_recovery.stop_reason(value)['message'] == message


def test_invalid_old_candidate_is_previewed_for_regeneration_without_changing_checkpoint(manuscript):
    tid, path = stopped(manuscript)
    output = {'paper_sections': [{'section_id': manuscript['sections'][0]['id'],
                                'text': '旧版无结构候选', 'degraded': True}],
              'completed_sections': 1, 'complete': False}
    db.execute('UPDATE tasks SET result=? WHERE id=?', (db.dumps(output), tid))
    before = db.one('SELECT * FROM tasks WHERE id=?', (tid,))
    response = manuscript['client'].get(path + '/resume-preflight')
    assert response.status_code == 200, response.text
    value = response.json()
    assert value['can_resume'] and value['candidates_to_regenerate'] == 1
    assert db.one('SELECT * FROM tasks WHERE id=?', (tid,)) == before


def test_task_response_exposes_historical_reason_without_permission_traversal(manuscript,monkeypatch):
    from app import paper_writing as paper
    tid,_=stopped(manuscript)
    before=db.one('SELECT * FROM tasks WHERE id=?',(tid,))
    monkeypatch.setattr(provenance,'revision_permissions',lambda *a:pytest.fail('Historical reason rendering must not trigger a source traversal'))
    value=paper.task_response(before)
    assert value['stop_reason']['code']=='SOURCE_ACCESS_REVOKED'
    assert value['stop_reason']['message']=='旧来源错误'
    assert db.one('SELECT * FROM tasks WHERE id=?',(tid,))==before
    assert not manuscript['calls']


def test_maintenance_pause_is_a_current_resume_blocker_even_with_empty_task_queue(manuscript):
    from app import runtime_api
    tid,path=stopped(manuscript)
    before=db.one('SELECT * FROM tasks WHERE id=?',(tid,))
    runtime_api.drain({'enabled':True})
    checked=manuscript['client'].get(path+'/resume-preflight').json()
    assert not checked['can_resume'] and checked['blockers'][0]['code']=='RUNTIME_DRAINING'
    response=manuscript['client'].post(path+'/resume',json={})
    assert response.status_code==409 and response.json()['detail']['code']=='RUNTIME_DRAINING'
    assert db.one('SELECT * FROM tasks WHERE id=?',(tid,))==before
    assert not manuscript['calls'] and not db.rows('SELECT * FROM generation_runs')
    runtime_api.drain({'enabled':False})
    assert manuscript['client'].get(path+'/resume-preflight').json()['can_resume']
