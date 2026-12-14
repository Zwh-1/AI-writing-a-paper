from copy import deepcopy
import pytest
from fastapi import HTTPException
from test_workbench import client,project,manual_package,save
from test_writing_continuity import chapter
from app import db,documents,provider,security,tasks,writing_task_context as wc


def sample(client):
    pid=project(client);manual_package(client,pid)
    chapter(client,pid,'不相关','UNRELATED_OTHER_CHAPTER。')
    sid=chapter(client,pid,'设计','\n'.join(f'LOCAL_UNIQUE_{i}。' for i in range(1,10)))
    r=documents.current(security.require_section(sid));doc=db.loads(r['document'],{})
    return pid,sid,doc,dict(section_id=sid,base_revision_id=r['id'],operation='revise',instruction='只改此段',target_node_ids=[doc['content'][4]['attrs']['nodeId']],reading_scope='selected_only')


def test_context_round_trip(client,monkeypatch):
    pid,sid,doc,body=sample(client);url=f'/api/v1/projects/{pid}'
    pre=client.post(url+'/writing-context/preview',json=body)
    assert pre.status_code==200,pre.text
    data=pre.json();assert [n['position'] for n in data['selection']['neighbors']]==[3,4,6,7]
    db.set_setting('provider',{**provider.config(),'model':'fixture','context_limit':120000,'max_output_tokens':2048})
    seen=[]
    def generate(system,user,images=None):
        v=db.loads(user);seen.append(user)
        if v.get('operation')=='review_candidate_discourse':
            return {'text':db.dumps({'coverage_complete':True,'findings':[],'rule_reviews':[{'rule_id':r['id'],'status':'satisfied','paragraph_indices':[0],'quote':v['candidate_paragraphs'][0]['text'],'reason':'合成资料'} for r in v.get('rule_applications',[])]}),'usage':{},'cost':0,'remote_id':'review','request_hash':'review'}
        return {'text':db.dumps({'paragraphs':[{'text':'这是新段落。'}]}),'usage':{},'cost':0,'remote_id':'fixture','request_hash':'fixture'}
    monkeypatch.setattr(provider,'generate',generate)
    t=client.post(f'/api/v1/sections/{sid}/writing-tasks',json={**body,'preview_hash':data['preview_hash']});assert t.status_code==200,t.text
    tid=t.json()['id'];assert tasks.run_one(tid)
    out=db.one('SELECT * FROM tasks WHERE id=?',(tid,));assert out['status']=='succeeded',out['error']
    request=next(u for u in seen if db.loads(u).get('operation')=='revise')
    assert all(f'LOCAL_UNIQUE_{i}' in request for i in (3,4,5,6,7))
    assert not any(f'LOCAL_UNIQUE_{i}' in u or 'UNRELATED_OTHER_CHAPTER' in u for u in seen for i in (1,2,8,9))
    trace=client.get(url+f'/tasks/{tid}/writing-context').json();assert trace['stages'] and not trace['legacy']
    assert trace['context_snapshot_id']==db.loads(out['result'])['context_snapshot_id']
    assert client.get(f'/api/v1/projects/{project(client,"另一项目")}/tasks/{tid}/writing-context').status_code==404
    assert save(client,sid,'手工修改。',body['base_revision_id']).status_code==200
    assert client.get(url+f'/tasks/{tid}/writing-context').json()['compatibility']['needs_review']
    assert client.post(f'/api/v1/sections/{sid}/accept',json={'task_id':tid,'base_revision_id':body['base_revision_id']}).status_code==409


def test_selection_boundaries(client):
    pid,sid,doc,body=sample(client);ids=body['target_node_ids'];other=doc['content'][1]['attrs']['nodeId']
    for invalid in ([],ids+ids,ids+[other],['gone']):
        resp=client.post(f'/api/v1/sections/{sid}/writing-tasks',json={**body,'target_node_ids':invalid});assert resp.status_code==422
    assert not db.one("SELECT id FROM tasks WHERE project_id=? AND kind='write'",(pid,))
    preview=wc.preview(pid,body);bounds=preview['selection'];modified=deepcopy(doc)
    modified['content'][0]['content'][0]['text']='越界'
    with pytest.raises(HTTPException):wc.verify_candidate(modified,doc,bounds)
    changed=client.post(f'/api/v1/sections/{sid}/writing-tasks',json={**body,'preview_hash':preview['preview_hash'],'instruction':'另外的要求'})
    assert changed.status_code==409


def test_mentor_stamp_and_adoption_lock(client):
    pid,sid,doc,body=sample(client);url=f'/api/v1/projects/{pid}/work-assistant/mentor'
    r=client.post(url+'/import',json={'section_id':sid,'text':'保留前提','criteria':'限定条件仍在'})
    assert r.status_code==200,r.text
    item=client.get(url).json()['items'][0];body.update(mentor_id=item['id'],mentor_stamp=item['stamp'])
    t=tasks.enqueue(pid,'write',body);root=wc.root_for(t)[1];assert root['task_type']=='mentor'
    db.execute("UPDATE mentor_tasks SET status='dismissed' WHERE id=?",(item['id'],))
    with pytest.raises(HTTPException):wc.attach(t,{},{})
    assert '导师意见' in wc.compatibility(root)['conflicts']
    db.execute('INSERT INTO locks VALUES(?,?)',(sid,body['target_node_ids'][0]))
    with pytest.raises(HTTPException):wc.validate_write(pid,security.require_section(sid),doc,doc,{'base_revision_id':body['base_revision_id'],'selection_scope':root['selection']})



def test_selected_candidate_and_preflight_change(client):
    pid,sid,doc,body=sample(client);task=tasks.enqueue(pid,'write',body);root=wc.root_for(task)[1]
    candidate=deepcopy(doc);candidate['content'][4]['content'][0]['text']='候选替换。'
    selected=wc.selected_candidate(candidate,root)
    assert len(selected['content'])==1 and selected['content'][0]['attrs']['nodeId']==doc['content'][4]['attrs']['nodeId']
    db.execute("UPDATE tasks SET status='running',execution_state='running',attempt=1 WHERE id=?",(task['id'],))
    live=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],));live['attempt']=1
    db.execute('UPDATE projects SET title=? WHERE id=?',('重新定位',pid))
    with pytest.raises(HTTPException) as err:wc.stage(live,'system','input',{})
    assert err.value.status_code==409
