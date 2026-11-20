from copy import deepcopy
import pytest
from test_paper_work_budget import work
from test_workbench import client
from app import db, documents, paper_writing
from app.writing_agent.common import unblob


def prepare(work, monkeypatch, blocks):
    c,pid,root,tid,run,_ = work
    sid=c.post(f'/api/v1/projects/{pid}/sections',json={'title':'系统实现','kind':'implementation'}).json()['id']
    doc=documents.normalize({'type':'doc','content':blocks})
    output={'complete':True,'paper_sections':[{'section_id':sid,'title':'系统实现','kind':'implementation','position':1,
            'document':doc,'text':documents.plain(doc),'manifest':{},'base_revision_id':None,
            'writing_quality':{'findings':[{'kind':'coherence','message':'仍需复核'}],'coverage_complete':True}}]}
    output['paper_hash']=paper_writing.paper_hash(output)
    row=db.one('SELECT payload FROM tasks WHERE id=?',(tid,));payload=db.loads(row['payload'],{});payload['snapshot']={}
    db.execute('UPDATE tasks SET payload=?,result=? WHERE id=?',(db.dumps(payload),db.dumps(output),tid))
    monkeypatch.setattr(paper_writing,'review',lambda *a:{'findings':[],'verification':'unverified_draft'})
    return c,pid,tid,sid,output


def paragraph(nid,text,**attrs):
    return {'type':'paragraph','attrs':{'nodeId':nid,**attrs},'content':[{'type':'text','text':text}]}


def test_exact_duplicate_edit_archives_candidate_preserves_sources_and_invalidates_review(work,monkeypatch):
    c,pid,tid,sid,output=prepare(work,monkeypatch,[paragraph('keep','相同的原始说明。',evidenceIds=['source']),paragraph('remove','相同的原始说明。',evidenceIds=['source'])])
    ledger=db.rows('SELECT * FROM generation_runs')
    body={'paper_hash':output['paper_hash'],'editorial_note':'删除逐字相同的普通说明副本，保留原文来源链接。',
          'operations':[{'section_id':sid,'keep_node_id':'keep','remove_node_id':'remove'}]}
    response=c.post(f'/api/v1/projects/{pid}/paper-writing/{tid}/deduplicate-blocks',json=body)
    assert response.status_code==200,response.text
    result=db.loads(db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result'])
    assert len(result['paper_sections'][0]['document']['content'])==1
    assert result['paper_sections'][0]['document']['content'][0]['attrs']['evidenceIds']==['source']
    assert result['paper_sections'][0]['writing_quality']['findings']==output['paper_sections'][0]['writing_quality']['findings']
    assert result['whole_paper_review']['status']=='outdated' and result['whole_paper_review_required']
    assert unblob(response.json()['previous_candidate_blob'])==output
    assert db.rows('SELECT * FROM generation_runs')==ledger


@pytest.mark.parametrize('mode',['different_text','extra_source','locked','wrong_hash'])
def test_unverified_duplicate_or_user_lock_is_not_removed(work,monkeypatch,mode):
    a=paragraph('keep','原说明。',evidenceIds=['one']);b=paragraph('remove','不同说明。' if mode=='different_text' else '原说明。',evidenceIds=['two'] if mode=='extra_source' else ['one'])
    c,pid,tid,sid,output=prepare(work,monkeypatch,[a,b])
    if mode=='locked':db.execute('INSERT INTO locks VALUES(?,?)',(sid,'remove'))
    response=c.post(f'/api/v1/projects/{pid}/paper-writing/{tid}/deduplicate-blocks',json={
        'paper_hash':'wrong' if mode=='wrong_hash' else output['paper_hash'],
        'editorial_note':'核对重复内容并保留全部原始来源绑定关系。',
        'operations':[{'section_id':sid,'keep_node_id':'keep','remove_node_id':'remove'}]})
    assert response.status_code in (409,422)
    assert db.loads(db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result'])==output


def test_identical_table_removal_keeps_source_explanation_and_repoints_reference(work,monkeypatch):
    def table(nid,description):
        return {'type':'table','attrs':{'nodeId':nid,'explanationNodeId':description},'content':[
            {'type':'tableRow','content':[{'type':'tableCell','content':[paragraph(nid+'cell','POST /apply')]}]}]}
    a,b=table('keep','kept-description'),table('remove','removed-description')
    blocks=[a,paragraph('kept-description','完整的保留说明。',describesFigureId='keep',evidenceIds=['one']),
            b,paragraph('removed-description','含义重复的副本说明。',describesFigureId='remove',evidenceIds=['one']),
            {'type':'paragraph','content':[{'type':'crossReference','attrs':{'targetId':'remove'}}]}]
    c,pid,tid,sid,output=prepare(work,monkeypatch,blocks)
    response=c.post(f'/api/v1/projects/{pid}/paper-writing/{tid}/deduplicate-blocks',json={
        'paper_hash':output['paper_hash'],'editorial_note':'两表的全部单元格相同，保留第二版完整说明与原始来源。',
        'acknowledge_editorial_removal':True,'operations':[{'section_id':sid,'keep_node_id':'keep',
        'remove_node_id':'remove','remove_explanation_node_id':'removed-description'}]})
    assert response.status_code==200,response.text
    after=db.loads(db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result'])
    doc=after['paper_sections'][0]['document']
    assert len(doc['content'])==3
    assert next(n for n in documents.nodes(doc) if n['type']=='crossReference')['attrs']['targetId']=='keep'
