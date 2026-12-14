"""Six author workflows are isolated, versioned and honest about verification."""
import io
import pytest
from PIL import Image
from app import db, parsers, project_state_registry
from app import work_assistant_inbox as inbox
from test_workbench import client, project, file, section, save


def url(pid, tail):return f'/api/v1/projects/{pid}/work-assistant/{tail}'
def get(client,pid,tail):
    r=client.get(url(pid,tail));assert r.status_code==200,r.text;return r.json()
def post(client,pid,tail,body):
    r=client.post(url(pid,tail),json=body);assert r.status_code==200,r.text;return r.json()
def decide(row,**values):
    return {'file_id':row['file_id'],'role':row['role'],'section_ids':row['section_ids'],'expected_stamp':row['stamp'],**values}
def new_gap(client,pid,**values):return post(client,pid,'gaps',{'title':'测试记录','criteria':'包含环境、版本与测量方法','kind':'material',**values})
def bind(client,pid,row,refs,checked=False,note='已核对原件'):
    return client.patch(url(pid,'gaps/'+row['id']),json={'expected_stamp':row['stamp'],'bindings':refs,'checked':checked,'note':note})
def mentor_action(client,pid,row,action,**values):
    return client.post(url(pid,'mentor/'+row['id']+'/transition'),json={
        'action':action,'expected_stamp':row['stamp'],'expected_revision_id':row['current_revision_id'],
        'section_id':row['section_id'],'criteria':'说明测量条件','resolution':'补充测试环境与范围',**values})


def test_empty_reads_are_read_only(client):
    pid=project(client)
    counts=lambda:[db.one('SELECT COUNT(*) AS n FROM '+t)['n'] for t in ('settings','tasks','audit','mentor_tasks','paper_plan_revisions')]
    before=counts()
    for part in ('inbox','resume','gaps','catalogue','impacts','evidence','mentor'):get(client,pid,part)
    assert counts()==before


def test_local_classification_is_explainable_and_does_not_mutate_roles(client):
    pid=project(client);original=file(client,pid,'学校规范：毕业论文格式要求，封面必须使用指定模板。')
    row=get(client,pid,'inbox')['items'][0]
    assert row['role']=='rules' and '格式要求' in row['reason']
    assert db.one('SELECT role FROM files WHERE id=?',(original['id'],))['role']=='research'
    assert not row['confirmed']
    post(client,pid,'inbox/confirm',{'decisions':[decide(row)]})
    assert db.one('SELECT role FROM files WHERE id=?',(original['id'],))['role']=='rules'
    assert get(client,pid,'inbox')['items'][0]['confirmed']


def test_corrected_name_is_project_local(client):
    pid=project(client);original=file(client,pid)
    row=get(client,pid,'inbox')['items'][0]
    post(client,pid,'inbox/confirm',{'decisions':[decide(row,role='supervisor')]})
    other=file(client,pid,'另一份同名资料')
    suggestion=next(r for r in get(client,pid,'inbox')['items'] if r['file_id']==other['id'])
    assert suggestion['role']=='supervisor' and '确认用途' in suggestion['reason']
    p2=project(client);file(client,p2,'另一份同名资料')
    assert get(client,p2,'inbox')['items'][0]['role']=='research'


def test_confirmation_rejects_stale_and_foreign_sections_atomically(client):
    pid=project(client);a=file(client,pid,'学校规范格式要求');b=file(client,pid,'测试记录')
    rows=get(client,pid,'inbox')['items'];foreign=section(client,project(client))
    decisions=[decide(r,role='supervisor') for r in rows];decisions[-1]['section_ids']=[foreign]
    assert client.post(url(pid,'inbox/confirm'),json={'decisions':decisions}).status_code==404
    assert all(r['role']=='research' for r in db.rows('SELECT role FROM files WHERE project_id=?',(pid,)))
    db.execute("UPDATE files SET role='data' WHERE id=?",(rows[0]['file_id'],))
    assert client.post(url(pid,'inbox/confirm'),json={'decisions':[decide(rows[0])]}).status_code==409


def test_duplicate_content_role_collision_is_reported_and_rolled_back(client):
    pid=project(client);a=file(client,pid,'相同内容');file(client,pid,'相同内容',role='rules')
    row=next(r for r in get(client,pid,'inbox')['items'] if r['file_id']==a['id'])
    assert client.post(url(pid,'inbox/confirm'),json={'decisions':[decide(row,role='rules')]}).status_code==409
    assert not db.setting(f'work_assistant:{pid}:classification_decision:{a["id"]}')


def test_local_only_model_classification_is_blocked_before_enqueue(client):
    pid=project(client);original=file(client,pid)
    db.execute("UPDATE files SET egress='local_only' WHERE id=?",(original['id'],))
    n=db.one('SELECT COUNT(*) AS n FROM tasks')['n']
    assert client.post(url(pid,'inbox/classify'),json={'file_ids':[original['id']],'model':True}).status_code==403
    assert db.one('SELECT COUNT(*) AS n FROM tasks')['n']==n
    assert post(client,pid,'inbox/classify',{'file_ids':[original['id']]})['items']


def test_model_response_is_only_a_suggestion_and_invalid_ids_fall_back(client,monkeypatch):
    from app import knowledge_model_bridge
    pid=project(client);original=file(client,pid,'研究结果用于模块分析')
    item=inbox.snapshot(pid,original)
    # No provider request is made in this test.
    monkeypatch.setattr(knowledge_model_bridge,'complete',lambda *a,**k:{'text':db.dumps({'items':[{'file_id':'invented','role':'rules','section_ids':[],'reason':'bad'}]})})
    result=inbox.run({'project_id':pid,'id':'synthetic','payload':db.dumps({'items':[item]})})
    assert result['items'][0]['method']=='local' and 'fallback_reason' in result['items'][0]
    assert db.one('SELECT role FROM files WHERE id=?',(original['id'],))['role']=='research'


def test_model_suggestion_retains_given_ids_without_adopting(client,monkeypatch):
    from app import knowledge_model_bridge
    pid=project(client);original=file(client,pid);sid=section(client,pid)
    monkeypatch.setattr(knowledge_model_bridge,'complete',lambda *a,**k:{'text':db.dumps({'items':[{'file_id':original['id'],'role':'rules','section_ids':[sid],'reason':'版式要求'}]})})
    result=inbox.run({'project_id':pid,'id':'synthetic','payload':db.dumps({'items':[inbox.snapshot(pid,original)]})})
    assert result['items'][0]['method']=='model'
    assert db.one('SELECT role FROM files WHERE id=?',(original['id'],))['role']=='research'


def test_checkpoint_survives_and_is_project_scoped(client):
    pid=project(client);sid=section(client,pid);save(client,sid,'第一版')
    post(client,pid,'checkpoint',{'section_id':sid,'note':'完成架构部分','next_step':'补充截图'})
    resumed=get(client,pid,'resume')
    assert resumed['section']['id']==sid and resumed['next_step']['label']=='补充截图'
    assert get(client,project(client),'resume')['checkpoint'] is None
    assert client.post(url(pid,'checkpoint'),json={'section_id':section(client,project(client))}).status_code==404


def test_latest_revision_drives_resume_without_checkpoint(client):
    pid=project(client);a=section(client,pid);b=section(client,pid)
    save(client,a,'版本一');save(client,b,'版本二')
    assert get(client,pid,'resume')['section']['id']==b


def test_resume_summary_reports_total_and_truncated_preview(client):
    pid=project(client);now=db.now()
    for index in range(15):
        status='outcome_unknown' if index in (0,1) else 'queued'
        db.execute('INSERT INTO tasks(id,project_id,kind,payload,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
                   (db.uid(),pid,'synthetic','{}',status,now,now))
    resumed=get(client,pid,'resume')
    assert len(resumed['tasks'])==12
    assert resumed['task_summary']=={'total_count':15,'preview_count':12,'has_more':True,
                                     'offset':0,'page_size':12,'by_status':{'outcome_unknown':2,'queued':13}}
    assert resumed['next_step']['label']=='先核对远端结果未知的任务'
    assert resumed['next_step']['task_id']==resumed['tasks'][0]['id']

    page=get(client,pid,'resume?task_offset=12')
    assert len(page['tasks'])==3
    assert page['task_summary']['offset']==12 and not page['task_summary']['has_more']


def test_unknown_remote_task_precedes_saved_checkpoint(client):
    pid=project(client);sid=section(client,pid);now=db.now()
    post(client,pid,'checkpoint',{'section_id':sid,'note':'保留的交接','next_step':'继续补充截图'})
    unknown_id=db.uid()
    db.execute('INSERT INTO tasks(id,project_id,kind,payload,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
               (unknown_id,pid,'synthetic','{}','outcome_unknown',now,now))
    resumed=get(client,pid,'resume')
    assert resumed['checkpoint']['note']=='保留的交接'
    assert resumed['next_step']['task_id']==unknown_id
    assert resumed['next_step']['label']=='先核对远端结果未知的任务'


def test_resume_uses_planned_section_without_revision(client):
    pid=project(client);sid=section(client,pid)
    resumed=get(client,pid,'resume')
    assert resumed['section']['id']==sid
    assert resumed['next_step']['label']=='规划当前章节'
    assert resumed['next_step']['section_id']==sid


def test_resume_does_not_navigate_to_archived_checkpoint_section(client):
    pid=project(client);sid=section(client,pid)
    post(client,pid,'checkpoint',{'section_id':sid,'note':'保留交接','next_step':'继续该章节'})
    db.execute("UPDATE sections SET state='archived' WHERE id=?",(sid,))
    resumed=get(client,pid,'resume')
    assert not resumed['checkpoint_section_available']
    assert resumed['next_step']['page']=='outline'
    assert resumed['next_step']['label']!='继续该章节'


def test_manual_gap_requires_binding_note_and_type(client):
    pid=project(client);original=file(client,pid);row=new_gap(client,pid,kind='execution')
    assert bind(client,pid,row,[],True).status_code==422
    assert bind(client,pid,row,[{'type':'file','id':original['id']}],True).status_code==422
    assert get(client,pid,'gaps')['items'][0]['state']=='open'


def test_gap_ready_becomes_stale_when_original_disabled(client):
    pid=project(client);original=file(client,pid);row=new_gap(client,pid)
    result=bind(client,pid,row,[{'type':'file','id':original['id']}],True)
    assert result.status_code==200,result.text
    assert get(client,pid,'gaps')['items'][0]['state']=='ready'
    db.execute('UPDATE files SET active=0 WHERE id=?',(original['id'],))
    assert get(client,pid,'gaps')['items'][0]['state']=='stale'


def test_gap_rejects_foreign_refs_and_concurrent_edit(client):
    pid=project(client);row=new_gap(client,pid);foreign=file(client,project(client))
    assert bind(client,pid,row,[{'type':'file','id':foreign['id']}]).status_code==404
    assert bind(client,pid,row,[],False).status_code==200
    assert bind(client,pid,row,[],False).status_code==409


def test_empty_gap_titles_and_notes_rejected(client):
    pid=project(client)
    assert client.post(url(pid,'gaps'),json={'title':' ','criteria':'x'}).status_code==422
    row=new_gap(client,pid);original=file(client,pid)
    assert bind(client,pid,row,[{'type':'file','id':original['id']}],True,note=' ').status_code==422


def test_mentor_import_is_idempotent_and_captures_baseline(client):
    pid=project(client);sid=section(client,pid);save(client,sid,'原有说明')
    body={'text':'1. 补充测试环境\n2. 说明测量方法','section_id':sid}
    first=post(client,pid,'mentor/import',body);second=post(client,pid,'mentor/import',body)
    assert first==second and first['count']==2
    items=get(client,pid,'mentor')['items']
    assert all(r['baseline_revision_id'] for r in items) and not any(r['changed'] for r in items)


def test_mentor_resolution_requires_changed_revision_and_separate_confirmation(client):
    pid=project(client);sid=section(client,pid);base=save(client,sid,'原有说明').json()['id']
    post(client,pid,'mentor/import',{'text':'补充测试环境','section_id':sid})
    row=get(client,pid,'mentor')['items'][0]
    assert mentor_action(client,pid,row,'ready').status_code==422
    updated=save(client,sid,'原有说明\n测试环境和方法已补充',base).json()['id']
    row=get(client,pid,'mentor')['items'][0]
    assert '测试环境和方法已补充' in row['diff']
    assert mentor_action(client,pid,row,'confirm').status_code==409
    result=mentor_action(client,pid,row,'ready');assert result.status_code==200,result.text
    result=mentor_action(client,pid,result.json(),'confirm');assert result.status_code==200,result.text
    assert result.json()['confirmation_current']
    save(client,sid,'又一次修改，结果需重核',updated)
    assert not get(client,pid,'mentor')['items'][0]['confirmation_current']


def test_mentor_stale_view_cannot_confirm_new_body(client):
    pid=project(client);sid=section(client,pid);base=save(client,sid,'原文').json()['id']
    post(client,pid,'mentor/import',{'text':'补充方法','section_id':sid})
    row=get(client,pid,'mentor')['items'][0]
    save(client,sid,'新原文',base)
    assert mentor_action(client,pid,row,'ready').status_code==409


def test_import_mentor_file_obeys_role_and_excluded_pages(client):
    pid=project(client);original=file(client,pid,'1. 核对统计范围\n2. 补充页码')
    assert client.post(url(pid,'mentor/import'),json={'file_id':original['id']}).status_code==422
    db.execute("UPDATE files SET role='supervisor' WHERE id=?",(original['id'],))
    assert post(client,pid,'mentor/import',{'file_id':original['id']})['count']==2


def test_mentor_foreign_section_does_not_create_records(client):
    pid=project(client);foreign=section(client,project(client))
    assert client.post(url(pid,'mentor/import'),json={'text':'意见','section_id':foreign}).status_code==404
    assert get(client,pid,'mentor')['items']==[]


def test_impact_review_is_bound_to_current_revision_and_source_state(client):
    pid=project(client);sid=section(client,pid);rid=save(client,sid,'待核对正文').json()['id']
    db.execute("UPDATE sections SET stale=1,stale_reason='学校规范变化' WHERE id=?",(sid,))
    row=get(client,pid,'impacts')['items'][0]
    post(client,pid,'impacts/'+sid+'/review',{'expected_stamp':row['stamp'],'note':'已对照规范原文'})
    assert get(client,pid,'impacts')['items'][0]['reviewed']
    save(client,sid,'正文继续调整',rid)
    assert not get(client,pid,'impacts')['items'][0]['reviewed']
    assert client.post(url(pid,'impacts/'+sid+'/review'),json={'expected_stamp':row['stamp'],'note':'旧界面'}).status_code==409


def test_source_dependency_uses_legacy_identity_version(client):
    pid=project(client);sid=section(client,pid);rid=save(client,sid,'来源支持').json()['id'];original=file(client,pid)
    source=db.one('SELECT * FROM sources WHERE file_id=?',(original['id'],))
    db.execute('INSERT INTO dependencies VALUES(?,?,?,?,?,?,?)',(db.uid(),pid,'source',source['id'],source['id'],sid,rid))
    assert get(client,pid,'impacts')['items']==[]
    db.execute('UPDATE files SET active=0 WHERE id=?',(original['id'],))
    assert get(client,pid,'impacts')['items'][0]['sources']


def test_graph_follows_real_dependencies_and_reverse_file_lookup(client):
    pid=project(client);sid=section(client,pid);rid=save(client,sid,'说明').json()['id'];original=file(client,pid)
    source=db.one('SELECT * FROM sources WHERE file_id=?',(original['id'],))
    db.execute('INSERT INTO dependencies VALUES(?,?,?,?,?,?,?)',(db.uid(),pid,'source',source['id'],source['id'],sid,rid))
    data=get(client,pid,'evidence?file_id='+original['id'])
    assert {n['type'] for n in data['nodes']}=={'section','source'}
    node=next(n for n in data['nodes'] if n['type']=='source')
    assert node['location']['fileId']==original['id'] and node['location']['pageNumber']==1
    assert data['edges'][0]['relation']=='依赖来源'
    foreign=file(client,project(client))
    assert client.get(url(pid,'evidence?file_id='+foreign['id'])).status_code==404


def test_graph_ignores_historical_revision_dependencies(client):
    pid=project(client);sid=section(client,pid);rid=save(client,sid,'原文').json()['id'];original=file(client,pid)
    source=db.one('SELECT * FROM sources WHERE file_id=?',(original['id'],))
    save(client,sid,'新正文',rid)
    db.execute('INSERT INTO dependencies VALUES(?,?,?,?,?,?,?)',(db.uid(),pid,'source',source['id'],source['id'],sid,rid))
    assert get(client,pid,'evidence?file_id='+original['id'])['nodes']==[]


def test_screenshot_import_preserves_original_image_without_inventing_text(client):
    pid=project(client);buffer=io.BytesIO();Image.new('RGB',(64,48),'white').save(buffer,format='PNG')
    response=client.post(f'/api/v1/projects/{pid}/files',files={'file':('系统首页.png',buffer.getvalue(),'image/png')},data={'role':'data'})
    assert response.status_code==200,response.text
    original=response.json()['file'];pages=list(parsers.parse_pages(buffer.getvalue(),'.png'))
    assert len(pages)==1 and not pages[0]['text'] and pages[0]['images'][0]['width']==64
    parsers.parse_file(original['id'],native_only=True)
    page=db.one('SELECT * FROM pages WHERE file_id=?',(original['id'],))
    assert page['has_visual'] and db.loads(page['images'])[0]['sha256']==original['sha256']


def test_invalid_screenshot_does_not_parse_as_text():
    with pytest.raises(ValueError):list(parsers.parse_pages(b'not an image','.png'))


def test_new_records_are_registered_for_project_backup(client):
    pid=project(client)
    post(client,pid,'checkpoint',{'note':'持久记录'})
    key=f'work_assistant:{pid}:checkpoint:latest'
    assert project_state_registry.owner_kind(key,pid)=='project_record'
    assert project_state_registry.owner_kind(key,project(client)) is None


@pytest.mark.parametrize('tail',['inbox','resume','gaps','catalogue','impacts','evidence','mentor'])
def test_unknown_project_never_reads_other_projects(client,tail):
    assert client.get(url('missing',tail)).status_code==404


def test_v2_envelope_and_auth_boundary(client):
    pid=project(client)
    response=client.get(f'/api/v2/projects/{pid}/work-assistant/resume')
    assert response.status_code==200,response.text
    assert response.json()['data']['next_step']['page']=='outline'
    headers=dict(client.headers);client.headers.pop('X-CSRF-Token')
    assert client.post(url(pid,'checkpoint'),json={'note':'bad'}).status_code==403
    client.headers.update(headers)


def test_classification_expires_after_page_correction(client):
    pid=project(client);original=file(client,pid)
    row=get(client,pid,'inbox')['items'][0]
    db.execute('UPDATE pages SET text=? WHERE file_id=?',('导师批注：补充依据',original['id']))
    assert client.post(url(pid,'inbox/confirm'),json={'decisions':[decide(row)]}).status_code==409


def test_confirmed_chapter_assignment_is_retained(client):
    pid=project(client);file(client,pid);sid=section(client,pid)
    row=get(client,pid,'inbox')['items'][0]
    post(client,pid,'inbox/confirm',{'decisions':[decide(row,section_ids=[sid])]})
    assert get(client,pid,'inbox')['items'][0]['section_ids']==[sid]


def test_plan_gap_binding_creates_candidate_without_adopting_or_faking_readiness(client):
    from test_paper_plans import setup_plan,with_req
    from app import paper_plans
    from app.writing_agent import evidence
    pid,sid,plan=setup_plan(client,lambda p:with_req(__import__('test_paper_plans').raw_plan(p),source_types=['material']))
    original=file(client,pid,'模块采用分层设计')
    source=db.one('SELECT id FROM sources WHERE file_id=?',(original['id'],))
    observed=evidence.create(pid,{'kind':'material_observation','origin_type':'source','origin_id':source['id']})
    row=get(client,pid,'gaps')['items'][0]
    assert row['state']=='open'
    assert bind(client,pid,row,[{'type':'evidence','id':observed['id']}],True).status_code==422
    assert bind(client,pid,row,[{'type':'evidence','id':observed['id']}]).status_code==200
    row=get(client,pid,'gaps')['items'][0]
    result=post(client,pid,'gaps/'+row['id']+'/plan-candidate',{'expected_stamp':row['stamp']})
    candidate=paper_plans.get(pid,result['candidate_id'])
    assert observed['id'] in candidate['content']['requirements'][0]['evidence_ids']
    assert paper_plans.head(pid)['revision_id']==plan['id']
    assert get(client,pid,'gaps')['items'][0]['state']=='open'


def test_model_classification_is_a_deduplicated_metered_task(client):
    pid=project(client);original=file(client,pid)
    first=post(client,pid,'inbox/classify',{'file_ids':[original['id']],'model':True})
    second=post(client,pid,'inbox/classify',{'file_ids':[original['id']],'model':True})
    assert first['task']['id']==second['task']['id'] and first['task']['kind']=='work_assistant_classify'
    assert not db.rows('SELECT * FROM generation_runs WHERE project_id=?',(pid,))


def test_work_assistant_records_survive_complete_bundle_restore(client):
    import json,sqlite3,zipfile
    from pathlib import Path
    from app import knowledge_transfer
    pid=project(client);sid=section(client,pid);file(client,pid)
    post(client,pid,'checkpoint',{'section_id':sid,'note':'保留当前进度','next_step':'补齐依据'})
    gap=new_gap(client,pid,section_id=sid)
    post(client,pid,'mentor/import',{'text':'补充测试环境','section_id':sid})
    archive=knowledge_transfer.export(pid)
    with zipfile.ZipFile(archive['path']) as package:
        manifest=json.loads(package.read('manifest.json'))
        assert f'work_assistant:{pid}:checkpoint:latest' in manifest['settings']
        assert f'work_assistant:{pid}:gap:{gap["id"]}' in manifest['settings']
    restored=knowledge_transfer.restore(Path(archive['path']).read_bytes(),{'expected_sha256':archive['sha256'],'mode':'isolated'})
    with sqlite3.connect(Path(restored['restored_data_directory'])/'workbench.sqlite3') as connection:
        values={k:json.loads(v) for k,v in connection.execute('SELECT key,value FROM settings')}
        assert values[f'work_assistant:{pid}:checkpoint:latest']['next_step']=='补齐依据'
        assert values[f'work_assistant:{pid}:gap:{gap["id"]}']['title']=='测试记录'
        assert connection.execute('SELECT COUNT(*) FROM mentor_tasks WHERE project_id=?',(pid,)).fetchone()[0]==1


def test_word_feedback_import_prefers_comments_to_manuscript_body(client):
    import zipfile
    from docx import Document
    pid=project(client);buffer=io.BytesIO();doc=Document();doc.add_paragraph('正文内容不应该成为导师修改事项。');doc.save(buffer)
    output=io.BytesIO()
    comments='<w:comments xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:comment w:id="7"><w:p><w:r><w:t>补充研究方法</w:t></w:r></w:p></w:comment><w:comment w:id="8"><w:p><w:r><w:t>核对引用页码</w:t></w:r></w:p></w:comment></w:comments>'
    with zipfile.ZipFile(io.BytesIO(buffer.getvalue())) as source,zipfile.ZipFile(output,'w') as target:
        for entry in source.infolist():target.writestr(entry,source.read(entry.filename))
        target.writestr('word/comments.xml',comments)
    response=client.post(f'/api/v1/projects/{pid}/files',files={'file':('导师批注.docx',output.getvalue(),'application/vnd.openxmlformats-officedocument.wordprocessingml.document')},data={'role':'supervisor'})
    assert response.status_code==200,response.text
    fid=response.json()['file']['id']
    imported=post(client,pid,'mentor/import',{'file_id':fid})
    assert imported['count']==2
    rows=get(client,pid,'mentor')['items']
    assert {r['comment'] for r in rows}=={'补充研究方法','核对引用页码'}
    assert {r['source_comment_id'] for r in rows}=={'7','8'}


def test_evidence_graph_resolves_observation_locations(client):
    from app.writing_agent import evidence
    pid=project(client);sid=section(client,pid);rid=save(client,sid,'材料说明').json()['id'];original=file(client,pid)
    source=db.one('SELECT id FROM sources WHERE file_id=?',(original['id'],))
    observed=evidence.create(pid,{'kind':'material_observation','origin_type':'source','origin_id':source['id']})
    db.execute('INSERT INTO dependencies VALUES(?,?,?,?,?,?,?)',(db.uid(),pid,'evidence',observed['id'],observed['origin_version'],sid,rid))
    result=get(client,pid,'evidence')
    node=next(n for n in result['nodes'] if n['type']=='evidence')
    assert node['location']['fileId']==original['id']
    assert not get(client,pid,'impacts')['items']


def test_acknowledged_failed_task_is_not_a_handoff_blocker(client):
    pid=project(client);original=file(client,pid)
    db.execute("UPDATE tasks SET status='failed',payload=? WHERE project_id=?",(db.dumps({'acknowledged_at':db.now()}),pid))
    assert not get(client,pid,'resume')['tasks']


def test_dismissal_requires_reason(client):
    pid=project(client);post(client,pid,'mentor/import',{'text':'修改说明'})
    row=get(client,pid,'mentor')['items'][0]
    assert mentor_action(client,pid,row,'dismiss',resolution=' ').status_code==422


def test_evidence_navigation_marks_disabled_original_stale(client):
    from app.writing_agent import evidence
    pid=project(client);sid=section(client,pid);rid=save(client,sid,'原始依据').json()['id'];original=file(client,pid)
    source=db.one('SELECT id FROM sources WHERE file_id=?',(original['id'],))
    observed=evidence.create(pid,{'kind':'material_observation','origin_type':'source','origin_id':source['id']})
    db.execute('INSERT INTO dependencies VALUES(?,?,?,?,?,?,?)',(db.uid(),pid,'evidence',observed['id'],observed['origin_version'],sid,rid))
    db.execute('UPDATE files SET active=0 WHERE id=?',(original['id'],))
    data=get(client,pid,'evidence')
    node=next(n for n in data['nodes'] if n['type']=='evidence')
    assert node['state']=='stale'
