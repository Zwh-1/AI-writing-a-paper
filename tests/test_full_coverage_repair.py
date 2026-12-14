import pytest
from test_ai_autopilot import client,seed,run,fake_model
from app import db,ai_autopilot as a,ai_rule_grounding as g,tasks,material_summary
from test_ai_rule_grounding import proof


def test_100_percent_means_every_item_and_every_source():
    for total in (1,20,21,100,2580):
        assert not a.measured(total,total,total-1)['target_met']
        assert not a.measured(total,total-1,total)['target_met']
        assert a.measured(total,total,total)['target_met']
        assert a.measured(total,total,total)['minimum_for_target']==total
    assert not a.fully_accounted({'materials':{'total':1,'automatic_completed':1},'rules':{'total':1,'automatic_completed':1},'extraction':{'total':10,'automatic_completed':9}})


def test_saved_complete_context_can_span_original_slices_but_forgery_cannot(client,monkeypatch):
    pid,f,ids=seed(client,monkeypatch,['摘要必须说明研究方法。'])
    rule=db.one('SELECT * FROM rules WHERE id=?',(ids[0],));source=a.rule_source(rule)
    full=source['text']+'\n原页备注：必须同时说明适用条件。'
    monkeypatch.setattr(a,'context',lambda *_:(source['text'],full))
    item={'evidence_units':[{'id':'P0','text':full,'kind':'page_context'}]}
    assert g.validate(rule,source,item,proof(ids=['P0']))['quote']==full
    forged={'evidence_units':[{'id':'P0','text':full+'伪造500字要求','kind':'page_context'}]}
    with pytest.raises(ValueError,match='不能在当前来源定位'):g.validate(rule,source,forged,proof(ids=['P0']))


def test_saved_grounding_replay_finishes_without_paid_request(client,monkeypatch):
    pid,f,ids=seed(client,monkeypatch,['摘要必须说明研究方法。']);rule=db.one('SELECT * FROM rules WHERE id=?',(ids[0],));source=a.rule_source(rule)
    full=source['text']+'\n原页完整备注。';monkeypatch.setattr(a,'context',lambda *_:(source['text'],full))
    fp=a.rule_fingerprint(rule,source)
    a.save_receipt(pid,'rule',rule['id'],{'fingerprint':fp,'completed':False,'state':'blocked','grounding_attempt':{'decision':proof(ids=['P0']),'task_id':'saved-task','run_id':'saved-run','model':'saved-model'}})
    monkeypatch.setattr(tasks,'model_call',lambda *a,**k:pytest.fail('Saved proof must not resend'))
    result=g.replay_saved(pid)
    assert result['fixed_ids']==ids and result['new_generation_requests']==0
    assert a.receipt(pid,'rule',rule['id'])['completed']
    assert g.replay_saved(pid)['fixed_ids']==[]


def test_replay_never_marks_unverified_ocr_as_complete(client,monkeypatch):
    pid,f,ids=seed(client,monkeypatch,['摘要必须说明研究方法。']);rule=db.one('SELECT * FROM rules WHERE id=?',(ids[0],))
    db.execute("UPDATE sources SET method='windows_ocr' WHERE id=?",(rule['source_id'],))
    result=g.replay_saved(pid)
    assert not result['fixed_ids'] and result['reasons']['original_comparison']==1
    assert not a.receipt(pid,'rule',rule['id']).get('completed')


def test_summary_exposes_extraction_gap_even_when_rule_count_is_complete():
    from app.ai_autopilot_outcome import summarize
    value=summarize({'materials':{'total':25,'automatic_completed':25},'rules':{'total':100,'automatic_completed':100},'extraction':{'total':10,'automatic_completed':9,'unread_visual_pages':2},'exceptions':[]})
    assert value['pending_sources']==1 and value['unread_visual_pages']==2
    assert '尚缺 1 个来源' in value['message']


def test_strict_policy_overrides_legacy_95_percent_setting(client):
    from test_workbench import project
    pid=project(client);db.set_setting('ai_autopilot_policy:'+pid,{'target_percent':95,'enabled':True})
    assert a.policy(pid)['target_percent']==100


def test_declared_writing_sample_has_example_context_without_keyword(client,monkeypatch):
    from app import material_policy
    pid,f,ids=seed(client,monkeypatch,['系统需要保存用户注册信息。'])
    db.execute("UPDATE files SET role='example' WHERE id=?",(f['id'],))
    material_policy.set_usages(pid,f['id'],{'usages':['example'],'source_kind':'writing_sample','note':'原件是一篇用于参考写法的完整论文范文'})
    rule=db.one('SELECT * FROM rules WHERE id=?',(ids[0],));source=a.rule_source(rule)
    choice={'purpose':'example','quote':source['text'],'reason':'已登记的论文范文描述它自身的系统功能，不是当前论文的规范','confidence':.98}
    a.apply_rule(pid,rule,source,choice,source['text'],'saved-task','saved-run','saved-model')
    assert a.receipt(pid,'rule',rule['id'])['completed']
    assert db.one('SELECT state FROM rules WHERE id=?',(rule['id'],))['state']=='reference_only'


def test_course_requirement_cannot_be_hidden_as_example_without_context(client,monkeypatch):
    pid,f,ids=seed(client,monkeypatch,['摘要必须说明研究方法。'])
    rule=db.one('SELECT * FROM rules WHERE id=?',(ids[0],));source=a.rule_source(rule)
    choice={'purpose':'example','quote':source['text'],'reason':'无示例上下文的课程要求不能被消除','confidence':.98}
    with pytest.raises(ValueError,match='未找到足以'):a.apply_rule(pid,rule,source,choice,source['text'],'task','run','model')


def test_original_comparison_does_not_repeat_text_only_grounding(client,monkeypatch):
    pid,f,ids=seed(client,monkeypatch,['摘要必须说明研究方法。'])
    db.execute("UPDATE sources SET method='windows_ocr' WHERE file_id=?",(f['id'],))
    rule=db.one('SELECT * FROM rules WHERE id=?',(ids[0],));source=a.rule_source(rule)
    a.save_receipt(pid,'rule',rule['id'],{'fingerprint':a.rule_fingerprint(rule,source),'ai_covered':True,'completed':False,'state':'blocked','reason':'原图尚未核对'})
    monkeypatch.setattr(g,'build',lambda *a,**k:pytest.fail('Already reviewed OCR needs image comparison, not another text request'))
    task=tasks.enqueue(pid,a.KIND,{'budget_limit':5})
    result=g.review_pending(task,task['id'])
    assert result['selected']==0 and not a.receipt(pid,'rule',rule['id'])['completed']


def test_saved_current_summary_survives_provider_settings_change_without_resend(client,monkeypatch):
    pid,f,ids=seed(client,monkeypatch)
    monkeypatch.setattr(material_summary,'generate',lambda *a,**k:pytest.fail('Current source summary must remain reusable'))
    calls=[];monkeypatch.setattr(tasks,'model_call',fake_model(calls))
    result=run(client,pid)
    assert result['status']=='succeeded'
    assert result['result']['materials']['automatic_completed']==1
