"""Model-reviewed files retain human-review state and native rendering evidence."""
from copy import deepcopy
from pathlib import Path
import pytest
from fastapi import HTTPException
from test_candidate_preview_export import candidate
from test_paper_candidate_text_editor import work
from test_workbench import client
from app import db, export_service, paper_delivery_export as delivery_export
from app import paper_delivery_policy as policy
from app import paper_review_identity


def reviewed(candidate,monkeypatch):
    c,pid,tid,sid,out,options=candidate
    out['whole_paper_review']={'status':'completed','coverage_complete':True,
        'paper_hash':out['paper_hash'],'findings':[]}
    db.execute("UPDATE tasks SET result=?,status='succeeded' WHERE id=?",(db.dumps(out),tid))
    task=db.one('SELECT * FROM tasks WHERE id=?',(tid,))
    body=policy.freeze(pid,'write_paper',{**db.loads(task['payload']),'delivery_mode':'one_day','budget_limit':10},tid,task['created_at'])
    db.execute('UPDATE tasks SET payload=? WHERE id=?',(db.dumps(body),tid))
    monkeypatch.setattr(paper_review_identity,'receipt_current',lambda *args:True)
    new_options={'mode':'draft','format':'docx','include_submission_copy':False,
        'reviewed_candidate_task_id':tid,'reviewed_candidate_hash':out['paper_hash']}
    return pid,tid,sid,out,new_options


def test_reviewed_snapshot_never_invents_adoption_or_human_approval(candidate,monkeypatch):
    pid,tid,sid,out,options=reviewed(candidate,monkeypatch)
    before={name:db.rows('SELECT * FROM '+name) for name in ('sections','revisions','citations','generation_runs')}
    prepared=export_service.prepare(pid,options)
    assert prepared['candidate_preview']['whole_review_complete'] is True
    assert prepared['candidate_preview']['human_review']=='pending'
    assert prepared['candidate_preview']['unadopted'] is True
    assert prepared['writing_report']['whole_paper_review']==out['whole_paper_review']
    assert '未作人工批准' in prepared['candidate_preview']['required_cover_note']
    assert before=={name:db.rows('SELECT * FROM '+name) for name in before}


@pytest.mark.parametrize('change',['missing_receipt','hard_blocker','wrong_hash','incomplete','submission'])
def test_false_complete_reports_and_submission_are_rejected(candidate,monkeypatch,change):
    pid,tid,sid,out,options=reviewed(candidate,monkeypatch)
    if change=='missing_receipt':monkeypatch.setattr(paper_review_identity,'receipt_current',lambda *args:False)
    elif change=='hard_blocker':out['whole_paper_review']['findings']=[{'severity':'blocker','message':'真实阻塞'}]
    elif change=='wrong_hash':options['reviewed_candidate_hash']='wrong'
    elif change=='incomplete':out['whole_paper_review']['coverage_complete']=False
    else:options['include_submission_copy']=True
    db.execute('UPDATE tasks SET result=? WHERE id=?',(db.dumps(out),tid))
    with pytest.raises(HTTPException):export_service.prepare(pid,options)


def test_export_followup_is_idempotent_and_inherits_original_deadline(candidate,monkeypatch):
    pid,tid,sid,out,options=reviewed(candidate,monkeypatch)
    root=db.one('SELECT * FROM tasks WHERE id=?',(tid,))
    before=db.rows('SELECT id,status,cost,reserved FROM generation_runs ORDER BY id')
    first=delivery_export.queue(root);second=delivery_export.queue(root)
    assert first['task_id']==second['task_id']
    child=db.one('SELECT * FROM tasks WHERE id=?',(first['task_id'],))
    assert child['kind']=='export'
    assert policy.policy(child)==policy.policy(root)
    assert db.loads(child['payload'])['include_submission_copy'] is False
    assert before==db.rows('SELECT id,status,cost,reserved FROM generation_runs ORDER BY id')


def test_every_pdf_page_is_rendered_and_geometry_checked(tmp_path):
    from reportlab.pdfgen import canvas
    document=canvas.Canvas(str(tmp_path/'论文.pdf'))
    for i in range(3):
        document.drawString(72,700,f'Page {i+1}: generated test document')
        document.showPage()
    document.save()
    result=delivery_export.check_pages(tmp_path)
    assert result['passed'] and result['page_count']==3
    assert len(list(tmp_path.glob('page-*.png')))==3
    assert result['human_visual_review']=='pending'


def test_pdf_text_outside_page_is_not_accepted(tmp_path):
    from reportlab.pdfgen import canvas
    document=canvas.Canvas(str(tmp_path/'论文.pdf'))
    document.drawString(-20,700,'Clipped text must remain a layout issue')
    document.save()
    result=delivery_export.check_pages(tmp_path)
    assert not result['passed']
