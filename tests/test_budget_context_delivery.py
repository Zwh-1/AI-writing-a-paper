from copy import deepcopy
import json
import pytest
from fastapi import HTTPException
from test_workbench import client, project, manual_package
from test_paper_budget import make_section
from app import paper_budget as budget, manuscript_counts as counts, paper_writing, db, documents, security, tasks, exports, export_service, delivery_snapshot, writing_task_context as wc


def test_mixed_count_full_path(client,monkeypatch):
    pid=project(client);manual_package(client,pid);sid=make_section(client,pid,'测试',10)
    doc=documents.text_document('中文 Paper tests。')
    doc['content'][0]['content'] += [{'type':'footnote','attrs':{'noteText':'脚注'}},{'type':'inlineFormula','attrs':{'latex':'x+y'}}]
    rev=documents.save(security.require_section(sid),doc,None);doc=db.loads(rev['document'])
    draft=budget.create_draft(pid,dict(total_min=5,total_target=10,total_max=12));rid=draft['budget']['id']
    assert draft['sections'][0]['actual_count']==4
    rule=budget.update_counting_rule(pid,draft['counting_rule']['id'],dict(scope={'footnote':True,'formula':True,'table_caption':True,'figure_caption':True}))
    frozen=budget.confirm(pid,rid);row=frozen['sections'][0];assert row['actual_count']==8 and row['material_status']=='missing'
    mixed=deepcopy(doc);mixed['content'] += [{'type':'figure','attrs':{'caption':'图题'}},{'type':'table','attrs':{'caption':'表题'},'content':[{'type':'text','text':'单元'}]},{'type':'citation','attrs':{'citationId':'DoNotCount'}}]
    assert counts.measure(mixed,'body',rule)['actual_count']==14
    assert counts.measure(mixed,'appendix',rule)['total']==0 and counts.measure(mixed,'appendix',rule)['excluded']
    draft2=budget.create_draft(pid,{'total_target':10,'total_min':5,'total_max':12})
    appendix_rule=budget.update_counting_rule(pid,draft2['counting_rule']['id'],{'scope':{'included_kinds':['appendix']}})
    assert counts.measure(mixed,'appendix',appendix_rule)['total']>0 and counts.measure(mixed,'body',appendix_rule)['total']==0
    with pytest.raises(HTTPException):counts.measure(doc,'body',{**rule,'algorithm_version':'unknown'})
    with pytest.raises(HTTPException):budget.update_counting_rule(pid,rule['id'],{'scope':{}})
    goal=security.require_section(sid)
    review=paper_writing.review({'paper_sections':[dict(section_id=sid,title=goal['title'],kind=goal['kind'],document=doc)]},dict(sections=[goal],paper_budget=frozen))
    metric=review['section_metrics'][0];assert metric['words']==8 and metric['budget_revision_id']==rid
    t=tasks.enqueue(pid,'write',dict(section_id=sid,base_revision_id=rev['id'],operation='revise'))
    monkeypatch.setattr(exports,'renderer',lambda:None)
    opts=delivery_snapshot.capture(pid,{'format':'docx','include_toc':False})
    prepared=delivery_snapshot.load(pid,opts['_snapshot'])[0]
    report=prepared['checks']['word_budget'];assert report['total_actual']==8 and report['budget_revision_id']==rid
    new=budget.create_draft(pid);assert new['counting_rule']['id']!=rule['id']
    budget.update_draft(pid,new['budget']['id'],{'total_target':11,'sections':[{'section_id':sid,'target':11}]})
    budget.confirm(pid,new['budget']['id']);root=wc.root_for(t)[1]
    assert wc.frozen_budget(pid,root,sid)['section_budget']['target']==10
    assert '篇幅预算' in wc.compatibility(root)['conflicts']
    out=export_service.generate(pid,opts);folder=exports.DATA/'exports'/out['export_id']
    assert (folder/'论文.docx').exists()
    assert json.loads((folder/'篇幅预算核对.json').read_text(encoding='utf8'))==report


def test_allocator_zero_caps_and_reserve(client):
    rows=[dict(section_id=str(i),weight=w,min=0,target=0,max=m,locked=False) for i,(w,m) in enumerate([(0,20),(1,6),(2,100)])]
    assert budget._allocate(15,rows)=={'0':0,'1':5,'2':10}
    assert budget._allocate(120,rows)=={'0':14,'1':6,'2':100}
    with pytest.raises(HTTPException):budget._allocate(130,rows)
    pid=project(client);sid=make_section(client,pid,'章节',1000)
    b=budget.create_draft(pid,dict(total_target=1100,reserve=100));rid=b['budget']['id']
    resp=budget.transfer(pid,rid,dict(from_section_id='reserve',to_section_id=sid,amount=100,reason='追加证据说明'))
    assert resp['validation']['feasible'] and resp['budget']['reserve']==0 and resp['sections'][0]['target']==1100
    with pytest.raises(HTTPException):budget.transfer(pid,rid,dict(from_section_id='reserve',to_section_id=sid,amount=1))
    assert client.get(f'/api/v1/projects/{pid}/budget').json()['limit']==client.get(f'/api/v1/projects/{pid}/expense-budget').json()['limit']
    assert client.get(f'/api/v1/projects/{pid}/word-budget').json()['budget']['id']==rid




def test_outline_split_merge_and_concurrent_draft(client):
    from app.budget_outline import restructure
    pid=project(client);a=make_section(client,pid,'原章',1000)
    first=budget.create_draft(pid,{'total_target':1000});budget.confirm(pid,first['budget']['id'])
    db.execute("UPDATE sections SET state='archived' WHERE id=?",(a,))
    b=make_section(client,pid,'分章甲',480);c=make_section(client,pid,'分章乙',480)
    split=budget.create_draft(pid);rid=split['budget']['id']
    req=dict(mode='split',sources=[a],sections=[b,c],expected_hash=split['revision_hash'])
    preview=restructure(pid,rid,req);assert sum(preview['assigned'].values())==1000
    assert budget.validate(pid,rid)['sums']['target']==960
    result=restructure(pid,rid,{**req,'apply':True,'preview_hash':preview['preview_hash']})
    with pytest.raises(HTTPException):budget.confirm(pid,rid,split['revision_hash'])
    budget.confirm(pid,rid,result['revision_hash'])
    db.execute("UPDATE sections SET state='archived' WHERE id IN (?,?)",(b,c))
    d=make_section(client,pid,'合并',900);merge=budget.create_draft(pid);rid=merge['budget']['id']
    req=dict(mode='merge',sources=[b,c],sections=[d],deduplicated_target=880,expected_hash=merge['revision_hash'])
    with pytest.raises(HTTPException):restructure(pid,rid,req)
    req.update(reviewed_duplicates=True);preview=restructure(pid,rid,req)
    assert preview['reserve']==120
    assert restructure(pid,rid,{**req,'apply':True,'preview_hash':preview['preview_hash']})['validation']['feasible']


def test_draft_combined_save_and_stale_rejection(client):
    pid=project(client);sid=make_section(client,pid,'原章',1000)
    draft=budget.create_draft(pid,{'total_target':1000});rid=draft['budget']['id']
    url=f'/api/v1/projects/{pid}/budget/revisions/{rid}'
    payload={'expected_hash':draft['revision_hash'],'sections':[{'section_id':sid,'weight':3}], 'counting_rule':{'scope':{'footnote':True}}}
    response=client.put(url,json=payload);assert response.status_code==200,response.text
    second=response.json();assert second['sections'][0]['weight']==3 and second['counting_rule']['scope']['footnote']
    assert client.put(url,json=payload).status_code==409
    assert client.post(url+'/confirm',json={'expected_hash':second['revision_hash']}).status_code==200
    assert client.patch(f'/api/v1/projects/{pid}',json={'target_words':2000}).status_code==409
