"""Candidate visuals are source-bound, immutable-history edits, never adoption."""
from copy import deepcopy
import pytest
from test_workbench import client
from test_paper_work_budget import work
from test_paper_candidate_editor import prepare,paragraph
from app import db,paper_writing,writing_review_context
from app.paper_candidate_text_editor import document_hash
from app.writing_agent.common import unblob


def request(sid,out):
 return {'request_id':'visual-repair-001','paper_hash':out['paper_hash'],'acknowledge_unverified_edit':True,'editorial_note':'根据原始源码中明确的步骤绘制处理流程，保留未经运行验证的边界。','sections':[{'section_id':sid,'document_hash':document_hash(out['paper_sections'][0]['document']),'visuals':[{'after_node_id':'p','evidence_ids':['original'],'spec':{'kind':'flowchart','title':'材料检查流程','nodes':[{'id':'a','label':'输入','shape':'start'},{'id':'b','label':'检查','shape':'process'},{'id':'c','label':'返回','shape':'end'}],'edges':[{'source':'a','target':'b'},{'source':'b','target':'c'}]}}]}]}


def test_source_bound_native_visual_is_editable_archived_and_idempotent(work,monkeypatch):
 c,pid,tid,sid,out=prepare(work,monkeypatch,[paragraph('p','输入后检查并返回结果，当前仅说明源码处理流程。',evidenceIds=['original'])])
 monkeypatch.setattr(paper_writing,'validate_request',lambda t:None)
 monkeypatch.setattr(writing_review_context,'restore',lambda *a:([{'id':'original','payload':{'text':'input();check();return result;'}}],{}))
 from app.ai_runtime import policy
 monkeypatch.setattr(policy,'frozen',lambda task:{'graph_version':'chapter.graph.v4'})
 before=db.rows('SELECT * FROM generation_runs');body=request(sid,out)
 response=c.post(f'/api/v1/projects/{pid}/paper-writing/{tid}/append-candidate-visuals',json=body)
 assert response.status_code==200,response.text
 value=response.json();saved=db.loads(db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result']);nodes=saved['paper_sections'][0]['document']['content']
 assert nodes[0]['type']=='figure' and nodes[1]['attrs']['describesFigureId']==nodes[0]['attrs']['nodeId']
 assert nodes[0]['attrs']['explanationNodeId']=='p' and nodes[0]['attrs']['evidenceIds']==['original']
 meta=db.loads(db.one('SELECT metadata FROM artifacts WHERE id=?',(nodes[0]['attrs']['artifactId'],))['metadata'])
 assert meta['spec']['kind']=='flowchart' and meta['needs_review'] is True
 assert saved['whole_paper_review']['status']=='outdated' and saved['whole_paper_review']['coverage_complete'] is False
 assert unblob(value['previous_candidate_blob'])==out
 assert db.rows('SELECT * FROM generation_runs')==before
 count=db.one('SELECT COUNT(*) n FROM artifacts')['n']
 again=c.post(f'/api/v1/projects/{pid}/paper-writing/{tid}/append-candidate-visuals',json=body)
 assert again.status_code==200 and again.json()['reused'] is True
 assert db.one('SELECT COUNT(*) n FROM artifacts')['n']==count


@pytest.mark.parametrize('mode',['source','version','lock','active','adopted'])
def test_visual_append_rejects_outside_sources_stale_or_locked_candidates(work,monkeypatch,mode):
 c,pid,tid,sid,out=prepare(work,monkeypatch,[paragraph('p','当前来源说明。',evidenceIds=['original'])]);monkeypatch.setattr(paper_writing,'validate_request',lambda t:None)
 body=request(sid,out)
 if mode=='source':body['sections'][0]['visuals'][0]['evidence_ids']=['invented']
 elif mode=='version':body['paper_hash']='stale'
 elif mode=='active':db.execute("UPDATE tasks SET status='running' WHERE id=?",(tid,))
 elif mode=='lock':db.execute('INSERT INTO locks(section_id,node_id) VALUES(?,?)',(sid,'p'))
 else:
  out['adoption']={'state':'adopted'};db.execute('UPDATE tasks SET result=? WHERE id=?',(db.dumps(out),tid))
 response=c.post(f'/api/v1/projects/{pid}/paper-writing/{tid}/append-candidate-visuals',json=body)
 assert response.status_code in (409,422),response.text
 assert db.loads(db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result'])==out


def test_refresh_keeps_spec_sources_text_and_old_asset_versions(work,monkeypatch):
 c,pid,tid,sid,out=prepare(work,monkeypatch,[paragraph('p','输入后检查并返回结果，当前仅说明源码处理流程。',evidenceIds=['original'])])
 monkeypatch.setattr(paper_writing,'validate_request',lambda t:None)
 monkeypatch.setattr(writing_review_context,'restore',lambda *a:([{'id':'original','payload':{'text':'input();check();return result;'}}],{}))
 response=c.post(f'/api/v1/projects/{pid}/paper-writing/{tid}/append-candidate-visuals',json=request(sid,out));assert response.status_code==200,response.text
 saved=db.loads(db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result']);doc=saved['paper_sections'][0]['document'];old=deepcopy(doc);figure=doc['content'][0];old_version=db.one('SELECT * FROM asset_versions WHERE id=?',(figure['attrs']['assetVersionId'],));before=db.rows('SELECT * FROM generation_runs')
 body={'request_id':'refresh-layout-001','paper_hash':saved['paper_hash'],'acknowledge_unverified_edit':True,'editorial_note':'仅按当前原生结构重绘布局并提高物理分辨率，保留来源、正文和旧版本。','sections':[{'section_id':sid,'document_hash':document_hash(doc),'node_ids':[figure['attrs']['nodeId']]}]}
 response=c.post(f'/api/v1/projects/{pid}/paper-writing/{tid}/refresh-candidate-visuals',json=body);assert response.status_code==200,response.text
 value=response.json();after=db.loads(db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result']);new_doc=after['paper_sections'][0]['document'];new_version=db.one('SELECT * FROM asset_versions WHERE id=?',(new_doc['content'][0]['attrs']['assetVersionId'],))
 assert old_version==db.one('SELECT * FROM asset_versions WHERE id=?',(old_version['id'],))
 assert db.loads(old_version['metadata'])['spec']==db.loads(new_version['metadata'])['spec']
 assert new_doc['content'][1:]==old['content'][1:] and new_doc['content'][0]['attrs']['nodeId']==figure['attrs']['nodeId']
 assert after['whole_paper_review']['status']=='outdated' and db.rows('SELECT * FROM generation_runs')==before
 assert value['operations'][0]['quality']['resolution_status']==value['operations'][0]['quality']['text_status']=='pass'
 count=db.one('SELECT COUNT(*) n FROM artifacts')['n'];again=c.post(f'/api/v1/projects/{pid}/paper-writing/{tid}/refresh-candidate-visuals',json=body)
 assert again.status_code==200 and again.json()['reused'] is True and db.one('SELECT COUNT(*) n FROM artifacts')['n']==count
 altered=deepcopy(body);altered['editorial_note']+='额外修改。';assert c.post(f'/api/v1/projects/{pid}/paper-writing/{tid}/refresh-candidate-visuals',json=altered).status_code==409


def test_more_than_five_visuals_can_be_appended_and_refreshed_in_one_chapter(work,monkeypatch):
 nodes=[paragraph('p'+str(i),'输入后检查并返回结果，当前仅说明源码处理流程。',evidenceIds=['original']) for i in range(7)]
 c,pid,tid,sid,out=prepare(work,monkeypatch,nodes)
 monkeypatch.setattr(paper_writing,'validate_request',lambda t:None)
 monkeypatch.setattr(writing_review_context,'restore',lambda *a:([{'id':'original','payload':{'text':'input();check();return result;'}}],{}))
 body=request(sid,out);base=body['sections'][0]['visuals'][0];proposals=[]
 for i in range(7):
  item=deepcopy(base);item['after_node_id']='p'+str(i);item['spec']['title']='材料处理'+str(i);proposals.append(item)
 body['sections'][0]['visuals']=proposals
 response=c.post(f'/api/v1/projects/{pid}/paper-writing/{tid}/append-candidate-visuals',json=body)
 assert response.status_code==200,response.text
 saved=db.loads(db.one('SELECT result FROM tasks WHERE id=?',(tid,))['result'])
 doc=saved['paper_sections'][0]['document'];figures=[n for n in doc['content'] if n['type']=='figure']
 assert len(figures)==7
 refresh={'request_id':'refresh-seven-001','paper_hash':saved['paper_hash'],'acknowledge_unverified_edit':True,
          'editorial_note':'按原始结构完整重绘七张图，保留全部来源及正文说明。',
          'sections':[{'section_id':sid,'document_hash':document_hash(doc),'node_ids':[n['attrs']['nodeId'] for n in figures]}]}
 response=c.post(f'/api/v1/projects/{pid}/paper-writing/{tid}/refresh-candidate-visuals',json=refresh)
 assert response.status_code==200,response.text
 assert len(response.json()['operations'])==7
