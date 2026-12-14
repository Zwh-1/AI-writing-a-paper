import pytest
from fastapi import HTTPException
from test_workbench import client, project, file
from app import db, parsers, provider, tasks, rule_pipeline, rule_governance
from app import material_observation_reuse as reuse, rule_source_accounting as accounting
from app.rule_extraction_coverage import VERSION, current_receipt


def test_identical_original_observations_recover_without_approval(client):
    a=project(client);b=project(client)
    donor=file(client,a,'相同原件。',role='rules');target=file(client,b,'相同原件。',role='rules')
    dp=db.one('SELECT * FROM pages WHERE file_id=?',(donor['id'],));tp=db.one('SELECT * FROM pages WHERE file_id=?',(target['id'],))
    sid=db.uid();db.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?)',(sid,donor['id'],dp['id'],db.dumps({'page':1,'transcription_scope':'selected_complete_passages'}),'原图独立条款。','原图独立条款。','rule_candidate','visual_transcription',1))
    db.execute("UPDATE pages SET review_state='reviewed' WHERE id=?",(dp['id'],))
    result=reuse.recover(target['id'],donor['id'])
    assert result['added']==1 and not result['approval_transferred']
    saved=db.one("SELECT * FROM sources WHERE file_id=? AND method='visual_transcription'",(target['id'],))
    assert saved['verified']==0 and db.loads(saved['locator'])['transcription_scope']=='selected_complete_passages'
    assert db.one('SELECT review_state FROM pages WHERE id=?',(tp['id'],))['review_state']=='unreviewed'
    assert reuse.recover(target['id'],donor['id'])['added']==0
    other=file(client,b,'不同原件。',role='rules')
    with pytest.raises(HTTPException):reuse.recover(other['id'],donor['id'])


def test_native_extraction_survives_optional_ocr_provider_failure(client,monkeypatch):
    pid=project(client);f=file(client,pid,'摘要必须说明方法。',role='rules')
    page=db.one('SELECT * FROM pages WHERE file_id=?',(f['id'],))
    db.execute('UPDATE pages SET has_visual=1 WHERE id=?',(page['id'],))
    from app import local_ocr
    monkeypatch.setattr(local_ocr,'capabilities',lambda:{'available':True})
    original_parse=parsers.parse_pages
    def visual_pages(*args,**kwargs):
        for item in original_parse(*args,**kwargs):yield {**item,'visual':True,'ocr_required':True}
    monkeypatch.setattr(parsers,'parse_pages',visual_pages)
    def fail(*a,**k):raise provider.ProviderError('unrelated unresolved remote call',unknown=True)
    monkeypatch.setattr(local_ocr,'run_batch',fail)
    with pytest.raises(provider.ProviderError):parsers.parse_file(f['id'],repair=True)
    saved=db.one('SELECT * FROM files WHERE id=?',(f['id'],))
    assert saved['status']=='ready' and saved['error']
    assert db.one('SELECT text FROM pages WHERE id=?',(page['id'],))['text']=='摘要必须说明方法。'


def test_accounting_reuses_same_page_literal_rules_and_preserves_pending(client):
    pid=project(client);f=file(client,pid,'摘要必须说明方法。其余指导尚未整理。',role='rules')
    source=rule_pipeline.source_scope(pid,[f['id']])[0]
    db.execute('INSERT INTO rules(id,project_id,source_id,statement,modality,created_at) VALUES(?,?,?,?,?,?)',
        (db.uid(),pid,source['id'],'摘要必须说明方法。','pending',db.now()))
    result=accounting.repair(pid,{})
    assert result['pending_sources']==1 and not result['provider_calls']
    report=client.get(f'/api/v1/projects/{pid}/rules/source-accounting').json()
    assert report['summary']['pending_sources']==1 and '其余指导' in report['items'][0]['missing_units'][0]['text']
    archives={(source['file_sha256'],source['page_number']):[{'quote':'其余指导尚未整理','kind':'knowledge','reason':'课程知识','archive_key':'archive','project_id':pid}]}
    repaired=accounting.repair(pid,archives)
    assert repaired['complete_sources']==1
    proof=db.loads(db.one('SELECT result FROM rule_work_items')['result'])['coverage']
    assert proof['complete'] and proof['dispositions'][0]['kind']=='knowledge'
    assert client.get(f'/api/v1/projects/{pid}/rules/source-accounting?limit=0').status_code==422
    assert client.get(f'/api/v1/projects/{pid}/rules/source-accounting?only_pending=false').json()['total']==1


def test_legacy_page_flags_and_unproved_work_do_not_count_as_current_coverage(client):
    pid=project(client);f=file(client,pid,'摘要必须说明方法。',role='rules')
    source=rule_pipeline.source_scope(pid,[f['id']])[0];page=db.one('SELECT * FROM pages WHERE file_id=?',(f['id'],))
    db.execute('INSERT INTO rule_page_checks VALUES(?,?,?,?,?)',(page['id'],rule_governance.page_hash(page),'complete_source_work_items','machine_covered',db.now()))
    assert not rule_governance.page_covered(page)
    assert not current_receipt({'result':'{}'})
    assert current_receipt({'result':db.dumps({'coverage':{'schema':VERSION,'complete':True}})})


def test_autopilot_does_not_count_legacy_terminal_work_as_coverage(client,monkeypatch):
    from test_ai_autopilot import seed
    from app import ai_autopilot
    pid,f,_=seed(client,monkeypatch)
    assert ai_autopilot.report(pid)['extraction']['automatic_completed']==1
    db.execute("UPDATE rule_work_items SET result='{}' WHERE project_id=?",(pid,))
    assert ai_autopilot.report(pid)['extraction']['automatic_completed']==0


def test_adoption_rejects_partial_original_before_switching_generation(client):
    from app import rule_rebuild
    pid=project(client);f=file(client,pid,'摘要必须说明方法。其余指导应详细比较。',role='rules')
    batch={'file_id':f['id'],'target_unit_ids':['u'],'units':[{'id':'u','text':'摘要必须说明方法。其余指导应详细比较。'}],
           'items':[{'unit_id':'u','quote':'摘要必须说明方法。','purpose':'recommendation','reason':'明确写作要求','conditions':[],'confidence':.99}]}
    with pytest.raises(ValueError,match='覆盖不完整'):
        rule_rebuild.adopt(pid,'synthetic-incomplete',[batch],{'auto_publish':False})
    assert not db.rows('SELECT * FROM rule_packages')
    assert not db.setting('retired_rule_ids:'+pid,[])


def test_archived_literal_requirement_restores_pending_candidate_without_approval(client):
    pid=project(client);f=file(client,pid,'摘要必须说明方法。',role='rules')
    donor=project(client);original=file(client,donor,'摘要必须说明方法。',role='rules')
    batch={'complete':True,'file_id':original['id'],'units':[{'id':'u','text':'摘要必须说明方法。','locator':{'page':1}}],
        'items':[{'unit_id':'u','quote':'摘要必须说明方法。','purpose':'requirement','scope':'abstract','reason':'原文完整要求'}]}
    db.set_setting('document_rule_rebuild:archive:batch:one',batch)
    result=accounting.restore_archived_candidates(pid)
    assert result['added_pending_candidates']==1 and result['adopted']==0
    saved=db.one('SELECT * FROM rules WHERE project_id=?',(pid,))
    assert saved['state']=='candidate' and saved['modality']=='pending' and saved['scope']=='abstract'
    assert accounting.restore_archived_candidates(pid)['added_pending_candidates']==0
    assert not db.rows('SELECT * FROM rule_packages')


def test_local_revalidation_does_not_fabricate_new_ai_participation(client,monkeypatch):
    from test_ai_autopilot import seed
    from app import ai_autopilot
    pid,f,_=seed(client,monkeypatch)
    row=db.one('SELECT * FROM rule_work_items WHERE project_id=?',(pid,))
    value=db.loads(row['result']);value.update(local_revalidation=True,ai_covered=False)
    db.execute('UPDATE rule_work_items SET result=? WHERE project_id=?',(db.dumps(value),pid))
    result=ai_autopilot.report(pid)['extraction']
    assert result['automatic_completed']==1 and result['ai_covered']==0 and result['coverage_complete']
