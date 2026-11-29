"""Already sealed chapters do not scan and revalidate old draft requests."""
import json
from app import writing_flow,tasks,paper_work_units,security,db
from test_workbench import client  # noqa: F401


def test_sealed_draft_recovery_does_not_revalidate_or_exempt_other_requests(tmp_path,monkeypatch):
    checkpoint=tmp_path/'checkpoint.json'
    checkpoint.write_text(json.dumps({'source_run_ids':['draft'],'section_id':'section'}),encoding='utf8')
    marker={'stage':'candidate_quality_review','candidate_blob':'blob'}
    monkeypatch.setattr(paper_work_units,'load_output',lambda *args:{'writing_candidate_checkpoint':marker})
    monkeypatch.setattr(security,'safe_object',lambda sha:checkpoint)
    def forbid(*args,**kwargs):raise AssertionError('sealed requests must not be rescanned')
    monkeypatch.setattr(tasks,'_validate_model_presend',forbid)
    monkeypatch.setattr(db,'rows',forbid)
    assert writing_flow.checkpointed_candidate_run_ids({'id':'task','project_id':'project'},already_covered={'draft'})==set()


def test_resume_source_validation_does_not_hold_sql_writer(monkeypatch):
    from app import paper_writing as paper
    task={'id':'task','project_id':'project','status':'incomplete','result':'{}'}
    monkeypatch.setattr(paper,'require_task',lambda *args:task)
    class Checked(Exception):pass
    def validate(value):
        assert not db.transaction_active()
        raise Checked()
    monkeypatch.setattr(paper,'validate_request',validate)
    import pytest
    with pytest.raises(Checked):paper.resume_normalized(task,{})


def test_resume_commit_refuses_a_candidate_changed_during_validation(client):
    from test_workbench import project
    from app import paper_writing as paper
    from fastapi import HTTPException
    import pytest
    pid=project(client);task=tasks.enqueue(pid,'write_paper',{})
    db.execute("UPDATE tasks SET status='incomplete',result='{}' WHERE id=?",(task['id'],))
    before=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    db.execute('UPDATE tasks SET result=? WHERE id=?',(db.dumps({'changed':True}),task['id']))
    with pytest.raises(HTTPException) as error:paper._resume_validated(before,{}, {},[])
    assert error.value.status_code==409
    assert db.one('SELECT status FROM tasks WHERE id=?',(task['id'],))['status']=='incomplete'


def test_candidate_scope_never_loads_old_sentence_analyses(monkeypatch):
    from app.writing_agent import paper_review
    monkeypatch.setattr(paper_review,'state',lambda pid:{'revision':1,'core_version_id':'core','target_snapshot_id':'snapshot'})
    def rows(sql,args):
        assert sql.startswith('SELECT id,title FROM sections')
        return [{'id':'section','title':'当前章'}]
    monkeypatch.setattr(db,'rows',rows)
    def forbid(*args,**kwargs):raise AssertionError('historical analysis read')
    monkeypatch.setattr(paper_review.sentences,'get',forbid)
    monkeypatch.setattr(paper_review.verification,'runs',forbid)
    result=paper_review.candidate_coverage('project',[{'section_id':'section','document':{'type':'doc','content':[]}}])
    assert result['historical_analyses_read'] is False and result['scope_complete']
    assert result['sections'][0]['analysis_id'] is None
    assert result['sections'][0]['revision_id'].startswith('candidate:')


def test_sealed_understanding_requests_do_not_restore_old_context_blobs(monkeypatch):
    from app import project_understanding
    def rows(sql,args):
        assert sql.startswith('SELECT id,json_extract')
        return [{'id':'done','writing_stage':'project_understanding'},
                {'id':'other','writing_stage':'candidate_draft'}]
    monkeypatch.setattr(db,'rows',rows)
    def forbid(*args,**kwargs):raise AssertionError('sealed context must not be restored')
    monkeypatch.setattr(security,'read_blob',forbid)
    assert project_understanding.checkpointed_run_ids({'id':'task','project_id':'project'},{},already_covered={'done'})==set()
