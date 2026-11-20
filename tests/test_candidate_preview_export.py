from copy import deepcopy
import pytest
from fastapi import HTTPException
from test_workbench import client  # noqa: F401
from test_paper_work_budget import work  # noqa: F401
from test_paper_candidate_editor import prepare,paragraph
from app import db,paper_writing,export_service,paper_candidate_preview_export as preview


@pytest.fixture
def candidate(work,monkeypatch):
    c,pid,tid,sid,out=prepare(work,monkeypatch,[paragraph('p','只讨论源码静态实现；执行状态未核验。')])
    payload=db.loads(db.one('SELECT payload FROM tasks WHERE id=?',(tid,))['payload'])
    payload['generation_order']=[sid]
    payload['snapshot']={'sections':[db.one('SELECT * FROM sections WHERE id=?',(sid,))]}
    db.execute("UPDATE tasks SET payload=?,status='incomplete' WHERE id=?",(db.dumps(payload),tid))
    monkeypatch.setattr(paper_writing,'validate_request',lambda t:None)
    options={'format':'docx','mode':'draft','include_submission_copy':False,
             'candidate_preview_task_id':tid,'candidate_preview_hash':out['paper_hash']}
    return c,pid,tid,sid,out,options


def test_preview_freezes_candidate_without_adoption_live_revision_or_charge(candidate):
    c,pid,tid,sid,out,options=candidate
    before={table:db.rows('SELECT * FROM '+table) for table in ('sections','revisions','citations','generation_runs','tasks')}
    result=preview.prepare(pid,options)
    assert result['candidate_preview']['unadopted'] is True
    assert result['candidate_preview']['whole_review_complete'] is False
    assert result['checks']['candidate_preview'] is True and result['writing_report'] is None
    assert db.loads(result['snapshot']['revisions'][sid]['document'])==out['paper_sections'][0]['document']
    assert result['snapshot']['revisions'][sid]['kind']=='unadopted_candidate_preview'
    assert result['snapshot']['findings'][0]['result']=='unknown'
    assert result['snapshot']['settings']['frontmatter:'+pid]['declaration_enabled'] is False
    assert before=={table:db.rows('SELECT * FROM '+table) for table in before}


@pytest.mark.parametrize('mode',['strict','submission','hash','active','adopted','superseded','review_complete'])
def test_preview_cannot_become_formal_or_relabel_review(candidate,mode):
    c,pid,tid,sid,out,options=candidate
    if mode=='strict':options['mode']='strict'
    elif mode=='submission':options['include_submission_copy']=True
    elif mode=='hash':options['candidate_preview_hash']='wrong'
    elif mode=='active':db.execute("UPDATE tasks SET status='running' WHERE id=?",(tid,))
    else:
        if mode=='adopted':out['adoption']={'review_state':'unverified'}
        elif mode=='superseded':out['superseded_by_task_id']='other'
        else:out['whole_paper_review']={'status':'completed','coverage_complete':True}
        db.execute('UPDATE tasks SET result=? WHERE id=?',(db.dumps(out),tid))
    with pytest.raises(HTTPException):preview.prepare(pid,options)


def test_generate_forces_visible_unreviewed_note_and_no_submission(candidate,monkeypatch):
    c,pid,tid,sid,out,options=candidate
    seen={}
    def renderer(pid,settings,task_id,prepared):
        seen.update(settings)
        eid=db.uid();db.execute('INSERT INTO exports VALUES(?,?,?,?,?,?)',(eid,pid,'{}','preview.docx','ready',db.now()))
        folder=exports.DATA/'exports'/eid;folder.mkdir(parents=True)
        (folder/'preview.docx').write_bytes(b'isolated preview renderer fixture')
        return {'export_id':eid}
    from app import exports
    monkeypatch.setattr(exports,'export_project',renderer)
    result=export_service.generate(pid,{**options,'cover_note':'','preserve_template':False})
    assert seen['cover_note']==preview.NOTE and seen['include_submission_copy'] is False
    meta=db.loads(db.one('SELECT manifest FROM exports WHERE id=?',(result['export_id'],))['manifest'])
    assert meta['candidate_preview']['paper_hash']==out['paper_hash']
    assert meta['candidate_preview']['live_manuscript_changed'] is False
    assert db.loads(db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result'])==out
