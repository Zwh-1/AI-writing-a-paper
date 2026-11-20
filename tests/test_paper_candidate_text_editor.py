"""Editorial prose corrections keep source bindings, locks and review blockers."""
from copy import deepcopy
import pytest
from test_workbench import client  # noqa: F401
from test_paper_work_budget import work  # noqa: F401
from test_paper_candidate_editor import prepare,paragraph
from app import db,paper_candidate_text_editor as editor,paper_writing
from app.writing_agent.common import unblob


def body(sid,output,doc):
    return {'paper_hash':output['paper_hash'],'acknowledge_unverified_edit':True,
        'editorial_note':'依据同一原始源码纠正承诺索引，并保留来源和待核验状态。',
        'sections':[{'section_id':sid,'document_hash':editor.document_hash(output['paper_sections'][0]['document']),'document':doc}]}


def test_exact_prose_edit_preserves_sources_and_known_blockers(work,monkeypatch):
    c,pid,tid,sid,out=prepare(work,monkeypatch,[paragraph('p','毕业资格承诺位于索引4。',evidenceIds=['original'])])
    monkeypatch.setattr(paper_writing,'validate_request',lambda t:None)
    out['whole_paper_review']={'status':'completed','buckets':{'hard_blocker':[{'kind':'source','message':'待解决'}]},'paper_hash':out['paper_hash']}
    db.execute('UPDATE tasks SET result=? WHERE id=?',(db.dumps(out),tid))
    new=deepcopy(out['paper_sections'][0]['document']);new['content'][0]['content'][0]['text']='毕业资格承诺位于索引3。'
    ledger=db.rows('SELECT * FROM generation_runs')
    response=c.post(f'/api/v1/projects/{pid}/paper-writing/{tid}/edit-candidate-text',json=body(sid,out,new))
    assert response.status_code==200,response.text
    saved=db.loads(db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result'])
    assert saved['paper_sections'][0]['document']['content'][0]['attrs']['evidenceIds']==['original']
    assert saved['whole_paper_review']['status']=='outdated' and saved['whole_paper_review']['buckets']==out['whole_paper_review']['buckets']
    assert saved['whole_paper_review_required'] and saved['paper_sections'][0]['writing_quality']['coverage_complete'] is False
    assert db.one('SELECT status FROM tasks WHERE id=?',(tid,))['status']=='incomplete'
    assert response.json()['requires_native_resume'] is True and saved['complete'] is True
    assert db.rows('SELECT * FROM generation_runs')==ledger
    assert unblob(response.json()['previous_candidate_blob'])==out


@pytest.mark.parametrize('acknowledged',[False,True])
def test_complete_unknown_review_edit_keeps_entire_ledger_and_requires_ack(work,monkeypatch,acknowledged):
    c,pid,tid,sid,out=prepare(work,monkeypatch,[paragraph('p','原始代码说明。',evidenceIds=['original'])])
    monkeypatch.setattr(paper_writing,'validate_request',lambda t:None)
    db.execute("UPDATE tasks SET status='outcome_unknown' WHERE id=?",(tid,))
    new=deepcopy(out['paper_sections'][0]['document']);new['content'][0]['content'][0]['text']='修订后的代码说明。'
    request=body(sid,out,new)
    request['acknowledge_possible_duplicate_charge']=acknowledged
    ledger=db.rows('SELECT * FROM generation_runs')
    r=c.post(f'/api/v1/projects/{pid}/paper-writing/{tid}/edit-candidate-text',json=request)
    assert r.status_code==(200 if acknowledged else 422),r.text
    assert db.rows('SELECT * FROM generation_runs')==ledger
    current=db.loads(db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result'])
    if acknowledged:
        assert current['whole_paper_review']['status']=='outdated'
        assert r.json()['requires_native_resume'] is True
    else:
        assert current==out


@pytest.mark.parametrize('mode',['valid','changed_source','locked'])
def test_explicit_precise_claim_correction_preserves_sources_and_requires_review(work,monkeypatch,mode):
    from app.paper_candidate_claim_edits import correction
    from app.writing_evidence_quality import text_hash
    text='版本唯一性只约束VERSION。'
    claim={'local_id':'c1','text':text,'text_hash':text_hash(text),'start_cp':0,'end_cp':len(text),
           'support':'supports','source_records':[{'type':'evidence','id':'original','version':'frozen'}],'evidence_ids':['original']}
    c,pid,tid,sid,out=prepare(work,monkeypatch,[paragraph('p',text,evidenceIds=['original'],claimEvidence=[claim])])
    monkeypatch.setattr(paper_writing,'validate_request',lambda t:None)
    edits=[{'node_id':'p','local_id':'c1','previous_text_hash':claim['text_hash'],'text':'非空组合键受到联合唯一约束。'}]
    doc=deepcopy(out['paper_sections'][0]['document']);doc['content'][0]=correction(doc['content'][0],edits)
    if mode=='changed_source':doc['content'][0]['attrs']['claimEvidence'][0]['source_records'][0]['version']='new'
    if mode=='locked':db.execute('INSERT INTO locks VALUES(?,?)',(sid,'p'))
    request=body(sid,out,doc);request['claim_span_edits']=edits
    before=db.rows('SELECT * FROM generation_runs')
    r=c.post(f'/api/v1/projects/{pid}/paper-writing/{tid}/edit-candidate-text',json=request)
    assert r.status_code==(200 if mode=='valid' else 422 if mode=='changed_source' else 409),r.text
    assert db.rows('SELECT * FROM generation_runs')==before
    if mode=='valid':
        saved=db.loads(db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result'])
        assert saved['paper_sections'][0]['document']['content'][0]['attrs']['claimEvidence'][0]['support']=='not_checked'
        assert saved['whole_paper_review']['status']=='outdated' and r.json()['requires_native_resume']


def test_retained_rendered_length_is_advisory_and_still_requires_full_review(work,monkeypatch):
    c,pid,tid,sid,out=prepare(work,monkeypatch,[paragraph('p','这是一段已经保存的静态实现说明。',evidenceIds=['original'])])
    monkeypatch.setattr(paper_writing,'validate_request',lambda t:None)
    payload=db.loads(db.one('SELECT payload FROM tasks WHERE id=?',(tid,))['payload'])
    payload['snapshot']={'sections':[{'id':sid,'target_words':2}]}
    db.execute('UPDATE tasks SET payload=? WHERE id=?',(db.dumps(payload),tid))
    doc=deepcopy(out['paper_sections'][0]['document'])
    doc['content'].insert(0,{'type':'heading','attrs':{'nodeId':'heading','level':2},'content':[{'type':'text','text':'实现说明'}]})
    r=c.post(f'/api/v1/projects/{pid}/paper-writing/{tid}/edit-candidate-text',json=body(sid,out,doc))
    assert r.status_code==200,r.text
    assert r.json()['operations'][0]['length_note']['severity']=='warning'
    assert r.json()['whole_paper_review_required'] is True
    assert r.json()['review_state']=='unverified'


def test_selected_nonspanned_explanation_correction_keeps_figure_and_source_links(work,monkeypatch):
    table={'type':'table','attrs':{'nodeId':'figure','explanationNodeId':'p'},'content':[]}
    p=paragraph('p','签名准备要求tokenId与signature。',describesFigureId='figure',evidenceIds=['router'],knowledgeUnitIds=['book'],documentReadingIds=['reading'])
    c,pid,tid,sid,out=prepare(work,monkeypatch,[table,p]);monkeypatch.setattr(paper_writing,'validate_request',lambda t:None)
    doc=deepcopy(out['paper_sections'][0]['document']);doc['content'][1]['content'][0]['text']='签名准备通过schema解析请求体。'
    request=body(sid,out,doc);request['bound_explanation_node_ids']=['p']
    r=c.post(f'/api/v1/projects/{pid}/paper-writing/{tid}/edit-candidate-text',json=request)
    assert r.status_code==200,r.text
    saved=db.loads(db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result'])['paper_sections'][0]['document']
    assert saved['content'][0]==out['paper_sections'][0]['document']['content'][0]
    assert saved['content'][1]['attrs']==out['paper_sections'][0]['document']['content'][1]['attrs']
    assert r.json()['whole_paper_review_required'] is True


@pytest.mark.parametrize('change',['source','lock','hash','span','claim_span','table','inline','abstract'])
def test_edit_cannot_change_provenance_or_protected_structures(work,monkeypatch,change):
    n=paragraph('p','原句。',evidenceIds=['original'])
    if change=='span':n['attrs']['describesFigureId']='bound-figure'
    if change=='claim_span':
        from app.writing_evidence_quality import text_hash
        n['attrs']['claimEvidence']=[{'local_id':'old','text':'原句。','text_hash':text_hash('原句。'),'start_cp':0,'end_cp':3}]
    if change=='table':n={'type':'table','attrs':{'nodeId':'table'},'content':[]}
    c,pid,tid,sid,out=prepare(work,monkeypatch,[n]);monkeypatch.setattr(paper_writing,'validate_request',lambda t:None)
    doc=deepcopy(out['paper_sections'][0]['document']);request=body(sid,out,doc)
    if change=='source':doc['content'][0]['attrs']['evidenceIds']=['invented']
    elif change=='lock':
        db.execute('INSERT INTO locks VALUES(?,?)',(sid,'p'));doc['content'][0]['content'][0]['text']='改句。'
    elif change=='hash':request['paper_hash']='changed'
    elif change in ('span','claim_span'):doc['content'][0]['content'][0]['text']='改句。'
    elif change=='table':doc['content'][0]['attrs']['title']='新增标题'
    elif change=='inline':doc['content'][0]['content'].append({'type':'citation','attrs':{'referenceId':'invented'}})
    else:
        out['paper_sections'][0]['kind']='abstract';out['paper_hash']=paper_writing.paper_hash(out)
        db.execute('UPDATE tasks SET result=? WHERE id=?',(db.dumps(out),tid));request['paper_hash']=out['paper_hash']
    response=c.post(f'/api/v1/projects/{pid}/paper-writing/{tid}/edit-candidate-text',json=request)
    assert response.status_code in (409,422),response.text
    assert db.loads(db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result'])==out
