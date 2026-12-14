import json
import pytest
from fastapi import HTTPException
from test_workbench import client, project, section
from app import db, documents, security
from app.outline_checks import check


def content(sid, *, questions=True):
    return {'protocol':'paper.outline.v1','research_questions':([{'id':'rq.main','text':'如何验证系统的关键需求？'}] if questions else []),
        'conflicts':[],'nodes':[{'id':'chapter.one','parent_id':None,'section_id':sid,'binding_type':'section_root','title':'系统设计','kind':'system_design','purpose':'说明架构选择及其依据。','planned_words':0,'research_question_ids':['rq.main'] if questions else [],'required_claims':['解释关键设计取舍'],'evidence_requirements':[],'planned_outputs':['架构图'],'scope_out':['未执行的性能结论'],'dependencies':[]}]}


def test_outline_author_confirm_and_project_keeps_empty_body(client):
    pid=project(client);sid=section(client,pid)
    before=security.require_section(sid)['current_revision_id']
    saved=client.post(f'/api/v1/projects/{pid}/outline-workspace/drafts',json={'content':content(sid)});assert saved.status_code==200,saved.text
    rid=saved.json()['id']
    report=client.post(f'/api/v1/projects/{pid}/outline-workspace/revisions/{rid}/check',json={});assert report.status_code==200,report.text
    assert report.json()['valid']
    confirmed=client.post(f'/api/v1/projects/{pid}/outline-workspace/revisions/{rid}/confirm',json={'base_revision_id':rid});assert confirmed.status_code==200,confirmed.text
    projected=client.post(f'/api/v1/projects/{pid}/outline-workspace/revisions/{rid}/project',json={});assert projected.status_code==200,projected.text
    after=security.require_section(sid)
    assert before==after['current_revision_id'] is None
    assert projected.json()['state']=='projected'
    assert db.one('select projected_revision_id from outline_heads where project_id=?',(pid,))['projected_revision_id']==rid


def test_outline_base_conflict_and_legacy_writes_blocked(client):
    pid=project(client);sid=section(client,pid);draft=content(sid)
    assert client.post(f'/api/v1/projects/{pid}/outline-workspace/drafts',json={'content':draft}).status_code==200
    conflict=client.post(f'/api/v1/projects/{pid}/outline-workspace/drafts',json={'base_revision_id':None,'content':draft})
    assert conflict.status_code==409 and conflict.json()['detail']['code']=='OUTLINE_BASE_CONFLICT'
    blocked=client.post(f'/api/v1/projects/{pid}/sections',json={'title':'绕过确认'})
    assert blocked.status_code==409


def test_outline_checks_depth_duplicate_questions_and_binding(client):
    pid=project(client);sid=section(client,pid);data=content(sid)
    chain=[];parent=None
    for i in range(7):
        identity=f'n{i}';chain.append({'id':identity,'parent_id':parent,'section_id':sid,'binding_type':'planned_heading','title':f'标题{i}','purpose':'说明职责','planned_words':0,'research_question_ids':[],'required_claims':[],'evidence_requirements':[],'planned_outputs':[],'scope_out':[],'dependencies':[]});parent=identity
    data['nodes']=chain
    report=check(pid,data,{})
    assert any(x['code']=='OUTLINE_DEPTH_EXCEEDED' for x in report['blocking'])
    data=content(sid);data['research_questions'].append({'id':'rq.orphan','text':'无人承接的问题'})
    assert any(x['code']=='OUTLINE_QUESTION_UNOWNED' for x in check(pid,data,{})['blocking'])


def test_outline_lock_rejects_field_change(client):
    pid=project(client);sid=section(client,pid);d=client.post(f'/api/v1/projects/{pid}/outline-workspace/drafts',json={'content':content(sid)}).json();rid=d['id']
    locked=client.post(f'/api/v1/projects/{pid}/outline-workspace/revisions/{rid}/locks',json={'locks':[{'node_id':'chapter.one','field':'title'}]});assert locked.status_code==200,locked.text
    changed=content(sid);changed['nodes'][0]['title']='擅自改名'
    response=client.post(f'/api/v1/projects/{pid}/outline-workspace/drafts',json={'base_revision_id':rid,'content':changed})
    assert response.status_code==409 and response.json()['detail']['code']=='OUTLINE_LOCK_CONFLICT'


def test_outline_workspace_project_isolation(client):
    a=project(client,'甲论文');b=project(client,'乙论文');sid=section(client,a)
    response=client.post(f'/api/v1/projects/{a}/outline-workspace/drafts',json={'content':content(sid)})
    assert response.status_code==200
    assert client.get(f'/api/v1/projects/{b}/outline-workspace').status_code==200
    assert client.get(f'/api/v1/projects/{b}/outline-workspace/revisions/{response.json()["id"]}').status_code==404


def test_existing_heading_catalogue_uses_real_node_id(client):
    pid=project(client);sid=section(client,pid);s=security.require_section(sid);doc={'type':'doc','content':[{'type':'heading','attrs':{'nodeId':'heading.real.1','level':2},'content':[{'type':'text','text':'真实小节'}]}]};saved=documents.save(s,doc,None)
    value=client.get(f'/api/v1/projects/{pid}/outline-workspace').json()
    assert any(x['node_id']=='heading.real.1' and x['revision_id']==saved['id'] for x in value['headings'])


def test_import_preview_does_not_create_sections_or_revisions(client,tmp_path):
    pid=project(client);sid=section(client,pid)
    before=db.one('select count(*) n from sections where project_id=?',(pid,))['n']
    section_revision=security.require_section(sid)['current_revision_id']
    response=client.post(f'/api/v1/projects/{pid}/files',files={'file':('草稿.md','# 第一章\n\n正文段落\n'.encode('utf-8'))},data={'role':'draft'})
    assert response.status_code==200,response.text
    fid=response.json()['file']['id']
    from app import parsers
    parsers.parse_file(fid)
    preview=client.post(f'/api/v1/projects/{pid}/outline-workspace/imports/preview',json={'file_id':fid,'mode':'outline'})
    assert preview.status_code==200,preview.text
    assert preview.json()['headings'][0]['title']=='第一章'
    assert preview.json()['formal_writes'] is False
    assert db.one('select count(*) n from sections where project_id=?',(pid,))['n']==before
    assert security.require_section(sid)['current_revision_id']==section_revision


def test_outline_migration_preview_and_apply_empty_body(client):
    pid=project(client);sid=section(client,pid);data=content(sid)
    first=client.post(f'/api/v1/projects/{pid}/outline-workspace/drafts',json={'content':data});assert first.status_code==200,first.text
    rid=first.json()['id']
    assert client.post(f'/api/v1/projects/{pid}/outline-workspace/revisions/{rid}/check',json={}).json()['valid']
    assert client.post(f'/api/v1/projects/{pid}/outline-workspace/revisions/{rid}/confirm',json={'base_revision_id':rid}).status_code==200
    assert client.post(f'/api/v1/projects/{pid}/outline-workspace/revisions/{rid}/project',json={}).status_code==200
    second=client.post(f'/api/v1/projects/{pid}/outline-workspace/drafts',json={'base_revision_id':rid,'content':data});assert second.status_code==200,second.text
    target=second.json()['id']
    assert client.post(f'/api/v1/projects/{pid}/outline-workspace/revisions/{target}/check',json={}).json()['valid']
    assert client.post(f'/api/v1/projects/{pid}/outline-workspace/revisions/{target}/confirm',json={'base_revision_id':target}).status_code==200
    base={'base_outline_revision_id':rid,'target_outline_revision_id':target,'mapping':[],'task_targets':{}}
    preview=client.post(f'/api/v1/projects/{pid}/outline-workspace/migrations/preview',json=base)
    assert preview.status_code==200,preview.text
    applied=client.post(f'/api/v1/projects/{pid}/outline-workspace/migrations/{preview.json()["migration_id"]}/apply',json={'preview_hash':preview.json()['preview_hash']})
    assert applied.status_code==200,applied.text
    assert applied.json()['state']=='projected'


def test_v2_ai_outline_candidate_requires_confirmation_and_author_adoption(client):
    pid=project(client);sid=section(client,pid)
    denied=client.post(f'/api/v1/projects/{pid}/outline-workspace/ai-candidates',json={})
    assert denied.status_code==422
    queued=client.post(f'/api/v1/projects/{pid}/outline-workspace/ai-candidates',json={'confirm_model_call':True})
    assert queued.status_code==200,queued.text
    task=queued.json();assert task['kind']=='outline_candidate_v2'
    candidate=content(sid)
    db.execute("UPDATE tasks SET status='succeeded',result=? WHERE id=?",(db.dumps({'protocol':'outline.candidate.v2','content':candidate,'requires_author_review':True}),task['id']))
    adopted=client.post(f'/api/v1/projects/{pid}/outline-workspace/ai-candidates/{task["id"]}/adopt',json={'base_revision_id':None})
    assert adopted.status_code==200,adopted.text
    assert adopted.json()['source_kind']=='ai_candidate'
    assert adopted.json()['state']=='draft'
    assert db.one('select projected_revision_id from outline_heads where project_id=?',(pid,))['projected_revision_id'] is None


def test_body_import_mapping_projects_only_after_author_confirmation(client):
    pid=project(client);sid=section(client,pid);data=content(sid)
    uploaded=client.post(f'/api/v1/projects/{pid}/files',files={'file':('正文草稿.md','# 第一章\n\n导入后保留的正文块。\n'.encode('utf-8'))},data={'role':'draft'})
    assert uploaded.status_code==200,uploaded.text
    from app import parsers
    parsers.parse_file(uploaded.json()['file']['id'])
    preview=client.post(f'/api/v1/projects/{pid}/outline-workspace/imports/preview',json={'file_id':uploaded.json()['file']['id'],'mode':'body'})
    assert preview.status_code==200,preview.text
    rid=client.post(f'/api/v1/projects/{pid}/outline-workspace/drafts',json={'content':data}).json()['id']
    block=preview.json()['blocks'][0]
    mapped=client.post(f'/api/v1/projects/{pid}/outline-workspace/imports/{preview.json()["import_id"]}/apply',json={'node_targets':{block['id']:'chapter.one'}})
    assert mapped.status_code==200,mapped.text
    assert mapped.json()['formal_writes'] is False
    data['imports']=mapped.json()['imports']
    draft=client.post(f'/api/v1/projects/{pid}/outline-workspace/drafts',json={'base_revision_id':rid,'content':data})
    assert draft.status_code==200,draft.text
    target=draft.json()['id']
    assert client.post(f'/api/v1/projects/{pid}/outline-workspace/revisions/{target}/check',json={}).json()['valid']
    assert client.post(f'/api/v1/projects/{pid}/outline-workspace/revisions/{target}/confirm',json={'base_revision_id':target}).status_code==200
    projected=client.post(f'/api/v1/projects/{pid}/outline-workspace/revisions/{target}/project',json={})
    assert projected.status_code==200,projected.text
    revision=documents.current(security.require_section(sid))
    assert '导入后保留的正文块。' in revision['text']


def test_body_import_projection_uses_doc_root_and_preserves_text(client):
    pid=project(client);sid=section(client,pid);data=content(sid)
    up=client.post(f'/api/v1/projects/{pid}/files',files={'file':('body.md','# 第一章\n\nmapped body content\n'.encode())},data={'role':'draft'});assert up.status_code==200,up.text
    from app import parsers
    parsers.parse_file(up.json()['file']['id'])
    imp=client.post(f'/api/v1/projects/{pid}/outline-workspace/imports/preview',json={'file_id':up.json()['file']['id'],'mode':'body'}).json()
    first=client.post(f'/api/v1/projects/{pid}/outline-workspace/drafts',json={'content':data}).json()
    block=imp['blocks'][0];mapped=client.post(f'/api/v1/projects/{pid}/outline-workspace/imports/{imp["import_id"]}/apply',json={'node_targets':{block['id']:'chapter.one'}}).json()
    data['imports']=mapped['imports'];draft=client.post(f'/api/v1/projects/{pid}/outline-workspace/drafts',json={'base_revision_id':first['id'],'content':data}).json();rid=draft['id']
    assert client.post(f'/api/v1/projects/{pid}/outline-workspace/revisions/{rid}/check',json={}).json()['valid']
    client.post(f'/api/v1/projects/{pid}/outline-workspace/revisions/{rid}/confirm',json={'base_revision_id':rid})
    response=client.post(f'/api/v1/projects/{pid}/outline-workspace/revisions/{rid}/project',json={})
    assert response.status_code==200,response.text
    document=db.loads(db.one('select document from revisions where section_id=? order by created_at desc limit 1',(sid,))['document'],{})
    assert document['type']=='doc' and any('mapped body content' in documents.plain(x) for x in document['content'])
