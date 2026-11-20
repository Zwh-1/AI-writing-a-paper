import pytest
from test_workbench import client  # noqa: F401
from test_paper_work_budget import work  # noqa: F401
from app import db,paper_candidate_text_editor as editor


def running(work):
    c,pid,root,tid,rid,_=work
    t=db.one('SELECT * FROM tasks WHERE id=?',(tid,));p=db.loads(t['payload']);p['generation_order']=['synthetic-section']
    db.execute("UPDATE tasks SET payload=?,status='running',attempt=1 WHERE id=?",(db.dumps(p),tid))
    return pid,tid,rid,db.loads(t['result'])['paper_hash']


def test_hold_only_fences_an_idle_complete_candidate_and_keeps_all_holds(work):
    pid,tid,rid,h=running(work);ledger=db.rows('SELECT * FROM generation_runs')
    result=editor.hold_before_first_review(pid,tid,h)
    assert result['held'] is True and result['model_request_interrupted'] is False
    assert db.rows('SELECT * FROM generation_runs')==ledger
    t=db.one('SELECT * FROM tasks WHERE id=?',(tid,));o=db.loads(t['result'])
    assert t['status']=='incomplete' and t['cancel_requested']==1
    assert o['complete'] is True and o['paper_hash']==h and not o.get('adoption')


@pytest.mark.parametrize('mode',['pending','sent','review_started','hash','incomplete'])
def test_hold_never_interrupts_or_replaces_active_work(work,mode):
    pid,tid,rid,h=running(work)
    if mode in ('pending','sent'):
        db.execute('UPDATE generation_runs SET task_id=?,status=? WHERE id=?',(tid,mode,rid))
    elif mode=='review_started':
        db.execute("UPDATE generation_runs SET task_id=?,status='completed',cost=0,manifest=? WHERE id=?",(tid,db.dumps({'paper_hash':h}),rid))
    elif mode=='hash':h='wrong'
    else:
        o=db.loads(db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result']);o['complete']=False
        db.execute('UPDATE tasks SET result=? WHERE id=?',(db.dumps(o),tid))
    before=db.one('SELECT * FROM tasks WHERE id=?',(tid,));ledger=db.rows('SELECT * FROM generation_runs')
    result=editor.hold_before_first_review(pid,tid,h)
    assert result['held'] is False
    assert db.one('SELECT * FROM tasks WHERE id=?',(tid,))==before
    assert db.rows('SELECT * FROM generation_runs')==ledger


@pytest.mark.parametrize('checkpointed',[True,False])
def test_optional_review_boundary_requires_a_paid_completed_recorded_checkpoint(work,checkpointed):
    pid,tid,rid,h=running(work)
    db.execute("UPDATE generation_runs SET task_id=?,status='completed',cost=0.01,manifest=? WHERE id=?",(tid,db.dumps({'paper_hash':h}),rid))
    o=db.loads(db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result'])
    o['whole_paper_review']={'paper_hash':h,'status':'running','run_ids':[rid] if checkpointed else []}
    db.execute('UPDATE tasks SET result=? WHERE id=?',(db.dumps(o),tid))
    before=db.rows('SELECT * FROM generation_runs')
    result=editor.hold_before_first_review(pid,tid,h,allow_checkpointed_review=True)
    assert result['held'] is checkpointed
    assert db.rows('SELECT * FROM generation_runs')==before


@pytest.mark.parametrize('status',['failed_before_send','rejected'])
def test_local_unsent_rejections_do_not_fence_a_safe_editorial_checkpoint(work,status):
    pid,tid,rid,h=running(work)
    db.execute('UPDATE generation_runs SET task_id=?,status=?,cost=NULL,manifest=? WHERE id=?',
        (tid,status,db.dumps({'paper_hash':h}),rid))
    before=db.rows('SELECT * FROM generation_runs')
    result=editor.hold_before_first_review(pid,tid,h,allow_checkpointed_review=True)
    assert result['held'] and result['model_request_interrupted'] is False
    assert db.rows('SELECT * FROM generation_runs')==before
