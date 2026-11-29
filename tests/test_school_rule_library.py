"""Cross-project school distribution, adoption, updates and withdrawal contracts."""
from copy import deepcopy
import io,json,zipfile
import pytest
from fastapi import HTTPException
from test_workbench import client,project,file,section,save,manual_package
from app import db,rules
from app import school_rule_library as library


def metadata(**extra):
    return {'scope_type':'school','title':'毕业论文规范','school':'甲大学','college':'计算机学院','major':'软件工程','degree':'本科','academic_year':'2026','version':'1.0.0','publisher':'学院规范整理者','description':'使用前核对原学校规范','license':'按发布者说明使用',**extra}

def profile(**extra):return {key:metadata(**extra)[key] for key in library.PROFILE}

def publisher(c,max_words=500,**meta):
    p=project(c,'不应出现在分享包的个人论文题目');f=file(c,p,f'中文摘要不得超过{max_words}字。\n正文必须依据真实来源。',role='rules')
    source=db.one('SELECT * FROM sources WHERE file_id=?',(f['id'],))
    db.execute("UPDATE pages SET review_state='reviewed' WHERE file_id=?",(f['id'],))
    identity=db.uid()
    db.execute('INSERT INTO rules(id,project_id,source_id,statement,modality,state,scope,checker,rule_key,value,operations,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
        (identity,p,source['id'],f'中文摘要不得超过{max_words}字。','mandatory','confirmed','abstract','word_max','word_count',str(max_words),db.dumps(['generate','polish']),db.now()))
    c.post(f'/api/v1/projects/{p}/rules',json={'statement':'本人的题目固定为个人研究系统。','modality':'recommended','scope':'global'})
    package=rules.publish(p)
    body={'metadata':metadata(**meta)}
    preview=c.post(f'/api/v1/projects/{p}/rule-library/publish-preview',json=body)
    assert preview.status_code==200,preview.text
    release=c.post(f'/api/v1/projects/{p}/rule-library/releases',json={**body,'expected_hash':preview.json()['hash'],'distribution_ack':True})
    assert release.status_code==200,release.text
    return p,f,identity,package,release.json()

def publish_new(c,p,**meta):
    body={'metadata':metadata(**meta)};preview=library.build_release(p,body)[1]
    response=c.post(f'/api/v1/projects/{p}/rule-library/releases',json={**body,'expected_hash':preview['hash'],'distribution_ack':True})
    assert response.status_code==200,response.text
    return response.json()

def adoption(c,p,release,**extra):
    body={'release_id':release['id'],'profile':profile(),'source_policy':'replace_sources',**extra}
    preview=c.post(f'/api/v1/projects/{p}/rule-library/adoption-preview',json=body)
    assert preview.status_code==200,preview.text
    return body,preview.json()

def adopt(c,p,release,**extra):
    body,preview=adoption(c,p,release,**extra)
    response=c.post(f'/api/v1/projects/{p}/rule-library/adopt',json={**body,'expected_hash':preview['hash'],'applicability_ack':True})
    assert response.status_code==200,response.text
    return response.json()


def test_distribution_excludes_personal_rules_project_ids_and_original_files(client):
    p,f,r,package,release=publisher(client)
    artifact=library.read_artifact(library.get_release(release['id']))
    raw=json.dumps(artifact,ensure_ascii=False)
    assert len(artifact['rules'])==1 and '本人的题目' not in raw and '不应出现在分享包' not in raw
    assert p not in raw and f['id'] not in raw and r not in raw and package['id'] not in raw
    assert artifact['sources'][0]['verification']=='publisher_excerpt_not_original_file'
    assert artifact['rules'][0]['semantics']['operations']==['generate','polish']
    download=client.get(f"/api/v1/rule-library/releases/{release['id']}/download")
    assert download.status_code==200
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        assert set(archive.namelist())=={'bundle.json','使用说明.md','规则原文.md'}
        assert json.loads(archive.read('bundle.json'))==artifact
    assert client.get('/api/v1/rule-library?q=甲大学').json()['items'][0]['id']==release['id']


def test_import_is_not_activation_and_supports_zip_and_repeated_install(client):
    p,_,_,_,release=publisher(client);target=project(client)
    download=client.get(f"/api/v1/rule-library/releases/{release['id']}/download")
    preview=client.post('/api/v1/rule-library/import-preview',files={'file':('学校规则.zip',download.content,'application/zip')})
    assert preview.status_code==200,preview.text
    assert preview.json()['activates_project'] is False
    applied=client.post('/api/v1/rule-library/imports',json={'artifact_sha256':preview.json()['artifact_sha256']})
    assert applied.status_code==200 and applied.json()['idempotent'] is True
    assert db.one('SELECT rule_package_id FROM projects WHERE id=?',(target,))['rule_package_id'] is None
    assert not db.rows('SELECT * FROM generation_runs')


def test_cross_project_adoption_rebinds_sources_and_preserves_author_and_body(client):
    source,_,_,_,release=publisher(client);target=project(client);manual_package(client,target)
    author=db.one('SELECT * FROM rules WHERE project_id=? AND source_id IS NULL',(target,))
    old=file(client,target,'乙学校原有参考要求。',role='rules')
    s=section(client,target);save(client,s,'已有论文正文，不因规则包采用而重写。')
    before=db.one('SELECT * FROM revisions WHERE id=(SELECT current_revision_id FROM sections WHERE id=?)',(s,))
    result=adopt(client,target,release)
    assert result['package_version']==2
    assert db.one('SELECT * FROM rules WHERE id=?',(author['id'],))==author
    assert db.one('SELECT active FROM files WHERE id=?',(old['id'],))['active']==0
    current=db.one('SELECT * FROM rule_packages WHERE id=?',(result['package_id'],));rows=db.loads(current['rules'],[])
    assert len(rows)==2 and author['id'] in {row['id'] for row in rows}
    imported=next(row for row in rows if row.get('source_id'))
    src=db.one('SELECT s.*,f.project_id FROM sources s JOIN files f ON f.id=s.file_id WHERE s.id=?',(imported['source_id'],))
    assert src['project_id']==target and imported['semantics']['target']=='section'
    assert imported['semantics']['document_kind']=='graduation_thesis'
    assert db.one('SELECT * FROM revisions WHERE id=?',(before['id'],))==before
    from app.rule_application_plan import build
    plan=build(current,{'id':'','kind':'abstract','title':'摘要'},'polish')
    assert imported['id'] in plan['loaded_rule_ids'] and not plan['revoked']
    assert db.one('SELECT rule_package_id FROM projects WHERE id=?',(source,))['rule_package_id']!=result['package_id']
    assert adopt(client,target,release)['idempotent'] is True
    assert len(db.rows('SELECT * FROM rule_packages WHERE project_id=?',(target,)))==2


@pytest.mark.parametrize('change',[{'school':'乙大学'},{'major':'计算机科学'},{'academic_year':'2027'},{'college':''}])
def test_wrong_school_major_or_year_cannot_activate(client,change):
    _,_,_,_,release=publisher(client);p=project(client)
    body,preview=adoption(client,p,release,profile={**profile(),**change})
    assert preview['issues']
    response=client.post(f'/api/v1/projects/{p}/rule-library/adopt',json={**body,'expected_hash':preview['hash'],'applicability_ack':True})
    assert response.status_code==409
    assert not db.one('SELECT rule_package_id FROM projects WHERE id=?',(p,))['rule_package_id']


def test_adoption_requires_confirmation_and_stale_preview_is_rejected(client):
    _,_,_,_,release=publisher(client);p=project(client);body,preview=adoption(client,p,release)
    assert client.post(f'/api/v1/projects/{p}/rule-library/adopt',json={**body,'expected_hash':preview['hash']}).status_code==422
    manual_package(client,p)
    assert client.post(f'/api/v1/projects/{p}/rule-library/adopt',json={**body,'expected_hash':preview['hash'],'applicability_ack':True}).status_code==409
    assert not db.setting('school_rule_binding:'+p)


def test_versions_are_immutable_and_local_edits_need_explicit_upgrade_choice(client):
    p,f,r,_,release=publisher(client);target=project(client);old=adopt(client,target,release)
    row=db.one('SELECT * FROM rules WHERE id=?',(r,));db.execute('UPDATE rules SET value=? WHERE id=?',('400',r));rules.publish(p)
    artifact,preview=library.build_release(p,{'metadata':metadata()})
    rejected=client.post(f'/api/v1/projects/{p}/rule-library/releases',json={'metadata':metadata(),'expected_hash':preview['hash'],'distribution_ack':True})
    assert rejected.status_code==409
    newer=publish_new(client,p,version='1.1.0')
    imported=old['rule_ids'][0];db.execute("UPDATE rules SET decision_note='本地修改记录' WHERE id=?",(imported,))
    _,preview=adoption(client,target,newer)
    assert preview['modified_rule_ids']==[imported] and preview['issues']
    upgraded=adopt(client,target,newer,replace_modified=True)
    assert upgraded['package_version']==2
    assert db.one('SELECT * FROM rules WHERE id=?',(imported,))['decision_note']=='本地修改记录'
    assert imported in db.setting('retired_rule_ids:'+target)
    active=db.one('SELECT rules FROM rule_packages WHERE id=?',(upgraded['package_id'],))
    assert db.loads(active['rules'],[])[0]['value']=='400'


def test_withdrawal_blocks_download_new_adoption_and_current_task_use(client):
    _,_,_,_,release=publisher(client);p=project(client);active=adopt(client,p,release)
    response=client.post(f"/api/v1/rule-library/releases/{release['id']}/withdraw",json={'expected_sha256':release['artifact_sha256'],'reason':'本地已确认该版本规范不再适用'})
    assert response.status_code==200
    assert client.get(f"/api/v1/rule-library/releases/{release['id']}/download").status_code==409
    from app.rule_task_context import validate_manifest
    with pytest.raises(HTTPException) as error:validate_manifest(p,{'rule_package_id':active['package_id']})
    assert error.value.status_code==409
    assert db.one('SELECT rule_package_id FROM projects WHERE id=?',(p,))['rule_package_id']==active['package_id']


def test_failed_conflict_adoption_rolls_back_all_project_records(client):
    _,_,_,_,release=publisher(client);p=project(client)
    db.execute('INSERT INTO rules(id,project_id,statement,modality,state,scope,checker,rule_key,value,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
        (db.uid(),p,'中文摘要至少800字。','mandatory','confirmed','abstract','word_min','word_count','800',db.now()))
    rules.publish(p);before={table:db.rows('SELECT * FROM '+table+' ORDER BY id') for table in ('rules','files','pages','sources','rule_packages','projects','project_revisions')}
    body,preview=adoption(client,p,release)
    result=client.post(f'/api/v1/projects/{p}/rule-library/adopt',json={**body,'expected_hash':preview['hash'],'applicability_ack':True})
    assert result.status_code==422,result.text
    assert {table:db.rows('SELECT * FROM '+table+' ORDER BY id') for table in before}==before
    assert not db.setting('school_rule_binding:'+p)


def test_tampered_unknown_semantics_and_archive_paths_are_rejected(client):
    _,_,_,_,release=publisher(client);artifact=library.read_artifact(library.get_release(release['id']))
    modified=deepcopy(artifact);modified['rules'][0]['statement']='被修改的规则'
    response=client.post('/api/v1/rule-library/import-preview',files={'file':('规则.json',json.dumps(modified).encode(),'application/json')})
    assert response.status_code==422
    modified=deepcopy(artifact);modified['rules'][0]['semantics']['schema']='rules.semantic.v999'
    modified=library.seal({k:modified[k] for k in ('schema','metadata','rules','sources')})
    assert client.post('/api/v1/rule-library/import-preview',files={'file':('规则.json',json.dumps(modified).encode(),'application/json')}).status_code==422
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,'w') as archive:
        archive.writestr('bundle.json',json.dumps(artifact));archive.writestr('../escape.txt','bad')
    assert client.post('/api/v1/rule-library/import-preview',files={'file':('rules.zip',stream.getvalue(),'application/zip')}).status_code==422


def test_publisher_cannot_export_local_only_sources_or_stale_preview(client):
    p,f,_,_,release=publisher(client);body={'metadata':metadata(version='1.0.1')};preview=library.build_release(p,body)[1]
    db.execute("UPDATE files SET egress='local_only' WHERE id=?",(f['id'],))
    assert client.post(f'/api/v1/projects/{p}/rule-library/releases',json={**body,'expected_hash':preview['hash'],'distribution_ack':True}).status_code==403


def test_generic_templates_need_actual_target_school_and_do_not_claim_official_identity(client):
    p,_,_,_,_=publisher(client)
    release=publish_new(client,p,scope_type='general_template',school='',college='',major='',academic_year='')
    target=project(client)
    assert library.get_release(release['id'])['trust']=='publisher_claim_checksum_only'
    active=adopt(client,target,release,profile=profile(school='乙大学',major='其他专业',academic_year='2027'))
    assert active['profile']['school']=='乙大学'



def test_switching_school_explicitly_retires_old_source_requirements_not_author_rules(client):
    _,_,_,_,a=publisher(client)
    _,_,_,_,b=publisher(client,max_words=400,school='乙大学')
    p=project(client);manual_package(client,p);first=adopt(client,p,a)
    _,blocked=adoption(client,p,b,profile=profile(school='乙大学'))
    assert blocked['issues']
    second=adopt(client,p,b,profile=profile(school='乙大学'),switch_profile=True)
    assert second['profile']['school']=='乙大学'
    assert set(first['rule_ids'])<=set(db.setting('retired_rule_ids:'+p))
    current=db.one('SELECT rules FROM rule_packages WHERE id=?',(second['package_id'],))
    rows=db.loads(current['rules'],[])
    assert any(not row.get('source_id') for row in rows)
    assert {r['statement'] for r in rows if r.get('source_id')}=={'中文摘要不得超过400字。'}
    assert len(db.rows('SELECT * FROM rule_packages WHERE project_id=?',(p,)))==3


def test_imported_cross_source_context_is_rebound_and_can_be_shared_again(client):
    _,_,_,_,original=publisher(client)
    artifact=library.read_artifact(library.get_release(original['id']))
    artifact=deepcopy(artifact);artifact['metadata']['version']='1.2.0'
    source={**artifact['sources'][0],'key':'s-'+'1'*24,'text':'四个层次包括背景、问题、技术和目的。','original_page':2}
    artifact['sources'].append(source)
    artifact['rules'][0]['semantics']['context_bindings']=[{'source_id':source['key'],'quote':source['text'],'purpose':'interpretation_only_not_project_facts'}]
    artifact=library.seal({k:artifact[k] for k in ('schema','metadata','rules','sources')})
    library.validate_artifact(artifact)
    release=library.install_artifact(artifact);p=project(client);active=adopt(client,p,release)
    package=db.one('SELECT * FROM rule_packages WHERE id=?',(active['package_id'],));row=db.loads(package['rules'],[])[0]
    binding=row['semantics']['context_bindings'][0]
    assert binding['source_id']!=source['key'] and binding['file_id']==active['file_ids'][0]
    from app.rule_semantics import source_contexts,source_issue
    contexts=source_contexts(p,[row]);assert source_issue(row,contexts[row['source_id']]) is None
    exported,_=library.build_release(p,{'metadata':metadata(title='学生适配包',version='1.0.0')})
    assert exported['rules'][0]['semantics']['context_bindings'][0]['source_id'] in {s['key'] for s in exported['sources']}
    db.execute("UPDATE files SET egress='local_only' WHERE id=?",(active['file_ids'][0],))
    contexts=source_contexts(p,[row]);assert '权限' in source_issue(row,contexts[row['source_id']])


@pytest.mark.parametrize('bad_value',[None,{},'bad',True])
def test_malformed_compiled_constraints_return_validation_errors(client,bad_value):
    _,_,_,_,release=publisher(client)
    value=deepcopy(library.read_artifact(library.get_release(release['id'])))
    value['rules'][0]['semantics']['compiled_checks']=bad_value
    value=library.seal({k:value[k] for k in ('schema','metadata','rules','sources')})
    response=client.post('/api/v1/rule-library/import-preview',files={'file':('bad.json',json.dumps(value).encode(),'application/json')})
    assert response.status_code==422,response.text



def test_imported_explanation_context_can_be_republished_and_has_current_source_hash(client):
    _,_,_,_,release=publisher(client);artifact=deepcopy(library.read_artifact(library.get_release(release['id'])))
    artifact['metadata']['version']='2.0.0';record=artifact['rules'][0]
    source=artifact['sources'][0];record['semantics']['context']={'source_id':source['key'],'text':source['text'],'role':'interpretation_only_not_current_project_evidence'}
    artifact=library.seal({k:artifact[k] for k in ('schema','metadata','rules','sources')});library.validate_artifact(artifact)
    release=library.install_artifact(artifact);p=project(client);active=adopt(client,p,release)
    package=db.one('SELECT * FROM rule_packages WHERE id=?',(active['package_id'],));row=db.loads(package['rules'],[])[0]
    from app.rule_semantics import source_contexts
    contexts=source_contexts(p,[row]);assert row['semantics']['context']['source_id']==row['source_id']
    assert row['semantics']['context']['context_hash']==contexts[row['source_id']]['context_hash']
    artifact,_=library.build_release(p,{'metadata':metadata(title='再次发布的学校规则')})
    library.validate_artifact(artifact)


def test_foreign_explanation_context_is_frozen_with_all_dependencies(client):
    _,_,_,_,release=publisher(client);artifact=deepcopy(library.read_artifact(library.get_release(release['id'])))
    artifact['metadata']['version']='3.0.0';source={**artifact['sources'][0],'key':'s-'+'2'*24,'text':'独立来源中的原文解释内容。','original_page':3}
    artifact['sources'].append(source);artifact['rules'][0]['semantics']['context']={'source_id':source['key'],'text':source['text'],'role':'interpretation_only_not_current_project_evidence'}
    artifact=library.seal({k:artifact[k] for k in ('schema','metadata','rules','sources')});library.validate_artifact(artifact)
    release=library.install_artifact(artifact);p=project(client);active=adopt(client,p,release)
    package=db.one('SELECT * FROM rule_packages WHERE id=?',(active['package_id'],));row=db.loads(package['rules'],[])[0]
    from app import security
    snapshot=db.setting('rule_package_source_snapshot:'+p+':'+active['package_id'])
    frozen=json.loads(security.safe_object(snapshot).read_text(encoding='utf-8'))['sources']
    assert row['semantics']['context']['source_id'] in frozen
    assert row['semantics']['context_bindings'][0]['source_id'] in frozen
    exported,_=library.build_release(p,{'metadata':metadata(title='跨来源解释再次发布')});library.validate_artifact(exported)



def test_unresolved_source_review_cannot_be_cleared_in_shared_contract(client):
    _,_,_,_,release=publisher(client);artifact=deepcopy(library.read_artifact(library.get_release(release['id'])))
    artifact['rules'][0]['semantics'].update(kind='unverified_observation',requires_source_review=False)
    artifact=library.seal({k:artifact[k] for k in ('schema','metadata','rules','sources')})
    assert client.post('/api/v1/rule-library/import-preview',files={'file':('bad.json',json.dumps(artifact).encode(),'application/json')}).status_code==422



def test_known_project_school_cannot_be_silently_overridden_by_package_selection(client):
    _,_,_,_,release=publisher(client);p=project(client)
    client.patch('/api/v1/projects/'+p,json={'brief':{'school':'乙大学','major':'软件工程','author':'保留的作者'}})
    body,preview=adoption(client,p,release)
    assert preview['issues']
    assert client.post(f'/api/v1/projects/{p}/rule-library/adopt',json={**body,'expected_hash':preview['hash'],'applicability_ack':True}).status_code==409
    active=adopt(client,p,release,switch_profile=True)
    brief=db.loads(db.one('SELECT brief FROM projects WHERE id=?',(p,))['brief'],{})
    assert brief['school']=='甲大学' and brief['author']=='保留的作者'
    assert active['profile']['school']==brief['school']


def test_school_adoption_syncs_project_cover_identity_and_later_drift_blocks_use(client):
    _,_,_,_,release=publisher(client);p=project(client);s=section(client,p);save(client,s,'已经存在的论文内容。')
    before=db.one('SELECT current_revision_id FROM sections WHERE id=?',(s,))
    active=adopt(client,p,release)
    brief=db.loads(db.one('SELECT brief FROM projects WHERE id=?',(p,))['brief'],{})
    assert brief['school']=='甲大学' and brief['major']=='软件工程'
    assert db.one('SELECT current_revision_id FROM sections WHERE id=?',(s,))==before
    client.patch('/api/v1/projects/'+p,json={'brief':{**brief,'school':'乙大学'}})
    from app.rule_task_context import validate_manifest
    with pytest.raises(HTTPException):validate_manifest(p,{'rule_package_id':active['package_id']})
    status=client.get(f'/api/v1/projects/{p}/rule-library/binding').json()
    assert status['profile']['school']=='乙大学' and status['profile_mismatch']==['school']
    response=client.post(f'/api/v1/projects/{p}/rule-library/publish-preview',json={'metadata':metadata()})
    assert response.status_code==409


def test_same_generic_release_can_be_explicitly_rebound_to_another_school(client):
    p,_,_,_,_=publisher(client);release=publish_new(client,p,scope_type='general_template',school='',college='',major='',academic_year='')
    target=project(client);first=adopt(client,target,release)
    second=adopt(client,target,release,profile=profile(school='乙大学'),switch_profile=True)
    from app.rule_task_context import validate_manifest
    validate_manifest(target,{'rule_package_id':second['package_id']})
    assert first['package_id']!=second['package_id']
    assert db.loads(db.one('SELECT brief FROM projects WHERE id=?',(target,))['brief'],{})['school']=='乙大学'


def test_identity_edit_after_adoption_preview_invalidates_confirmation(client):
    _,_,_,_,release=publisher(client);p=project(client);body,preview=adoption(client,p,release)
    client.patch('/api/v1/projects/'+p,json={'brief':{'school':'甲大学','major':'软件工程'}})
    assert client.post(f'/api/v1/projects/{p}/rule-library/adopt',json={**body,'expected_hash':preview['hash'],'applicability_ack':True}).status_code==409
