"""Tests for the opt-in Markdown reading-pack and publication gate."""
import io
import zipfile
from test_workbench import client, project, file
from app import db, parsers, knowledge_units


def text_file(c, pid, name='article.md', text='# Heading\n\nA stable paragraph about identity.'):
    response = c.post(f'/api/v1/projects/{pid}/files', files={'file': (name, text.encode(), 'text/markdown')}, data={'role': 'research'})
    assert response.status_code == 200, response.text
    record = response.json()['file']
    parsers.parse_file(record['id'], native_only=True)
    return db.one('select * from files where id=?', (record['id'],))


def test_literature_library_projects_are_opt_in_and_projection_is_reproducible(client):
    pid = project(client)
    original = text_file(client, pid)
    assert client.get(f'/api/v1/projects/{pid}/literature-library').json()['enabled'] is False
    assert client.put(f'/api/v1/projects/{pid}/literature-library/settings', json={'paused': False}).status_code == 200
    response = client.post(f'/api/v1/projects/{pid}/literature-library/documents/{original["id"]}/candidates', json={})
    assert response.status_code == 200, response.text
    candidate = response.json()['parse']['id']
    detail = client.get(f'/api/v1/projects/{pid}/literature-library/versions/{candidate}').json()
    projection = client.get(f'/api/v1/projects/{pid}/literature-library/versions/{candidate}/projection').json()
    assert projection['snapshot_hash'] == detail['snapshot_hash']
    assert 'source:' + original['id'] in projection['markdown']
    assert client.get(f'/api/v1/projects/{pid}/literature-library').json()['documents'][0]['current_parse_id'] is None


def test_candidate_does_not_replace_existing_head_until_publish(client):
    pid = project(client)
    original = text_file(client, pid, text='Original stable source.')
    old = knowledge_units.build(pid, original['id'])
    assert client.put(f'/api/v1/projects/{pid}/literature-library/settings', json={}).status_code == 200
    candidate = client.post(f'/api/v1/projects/{pid}/literature-library/documents/{original["id"]}/candidates', json={}).json()['parse']['id']
    assert db.one('select parse_id from knowledge_heads where file_id=?', (original['id'],))['parse_id'] == old['id']
    assert candidate != old['id']


def test_pack_contains_manifest_original_is_opt_in(client):
    pid = project(client)
    original = text_file(client, pid, text='# Read me\n\nExact text.')
    client.put(f'/api/v1/projects/{pid}/literature-library/settings', json={})
    candidate = client.post(f'/api/v1/projects/{pid}/literature-library/documents/{original["id"]}/candidates', json={}).json()['parse']['id']
    pack = client.post(f'/api/v1/projects/{pid}/literature-library/versions/{candidate}/reading-pack', json={})
    assert pack.status_code == 200
    assert pack.headers.get('x-literature-manifest-id')
    manifest_id=pack.headers['x-literature-manifest-id']
    assert client.get(f'/api/v1/projects/{pid}/literature-library/reading-packs/{manifest_id}').status_code == 200
    assert client.post(f'/api/v1/projects/{pid}/literature-library/versions/{candidate}/reading-pack', json={'include_original': True}).status_code == 409
    with zipfile.ZipFile(io.BytesIO(pack.content)) as archive:
        names = set(archive.namelist())
        assert {'document.md', 'blocks.json', 'metadata.json', 'quality.json', 'manifest.json'} <= names
        assert not any(name.startswith('original/') for name in names)


def approval(record):
    return dict(expected_revision=record['review']['revision'],expected_head_id=record['current_parse_id'],
                snapshot_hash=record['snapshot_hash'],reference_revision=record['reference_revision'],
                reviewer='test',reason='checked source',impact_reviewed=True,acknowledged_warnings=True)


def test_isolation_publish_correct_rollback(client,monkeypatch):
    from app import literature_library as lib,knowledge_service,content_view,model_install
    from fastapi import HTTPException
    import pytest
    monkeypatch.setattr(model_install,'status',lambda *a,**k:{'ready':False})
    pid=project(client);lib.enable(pid); f=text_file(client,pid,text='FirstSecretToken\n\nSecondParagraph')
    r=lib.create_candidate(pid,f['id']); key=r['parse']['id']; path=f'/api/v1/projects/{pid}/literature-library/versions/{key}'
    assert not knowledge_service.search(pid,'FirstSecretToken')['items']
    assert not knowledge_service.search(pid,'FirstSecretToken',collection='originals')['items']
    assert client.post(f'/api/v1/projects/{pid}/search',json={'query':'FirstSecretToken','kind':'research','include_inactive':True}).json()==[]
    assert client.get(f'/api/v1/files/{f["id"]}/download').status_code == 409
    assert client.get(f'/api/v1/projects/{pid}/advanced/files/{f["id"]}').status_code == 409
    with pytest.raises(HTTPException):content_view.file_units(pid,f['id'])
    with pytest.raises(HTTPException):knowledge_units.activate_parse(pid,key)
    assert client.post(path+'/publish',json=approval(r)).status_code==200
    assert client.get(f'/api/v1/files/{f["id"]}/download').status_code == 200
    assert knowledge_service.search(pid,'FirstSecretToken')['items']
    r=lib.create_candidate(pid,f['id']);uid=r['parse']['id']
    blocks=db.rows('select * from knowledge_units where parse_id=? order by ordinal',(uid,))
    body={**approval(r),'unit_id':blocks[0]['id'],'expected_hash':blocks[0]['content_hash'],'text':'CandidateUniqueTerm','order':[b['id'] for b in reversed(blocks)]}
    with pytest.raises(HTTPException):lib.correct(pid,uid,{**body,'expected_hash':'bad'})
    assert db.one('select count(*) n from knowledge_parses where file_id=?',(f['id'],))['n']==2
    changed=lib.correct(pid,uid,body)
    assert not knowledge_service.search(pid,'CandidateUniqueTerm')['items']
    assert content_view.file_units(pid,f['id'])[1]==key
    assert lib.publish(pid,changed['parse']['id'],approval(changed))['published']
    assert knowledge_service.search(pid,'CandidateUniqueTerm')['items']
    assert not knowledge_service.search(pid,'FirstSecretToken')['items']
    originals=knowledge_service.search(pid,'CandidateUniqueTerm',collection='originals')['items']
    assert originals and all(item.get('knowledge_unit_id') for item in originals)
    assert not knowledge_service.search(pid,'FirstSecretToken',collection='originals')['items']
    assert client.post(f'/api/v1/projects/{pid}/search',json={'query':'FirstSecretToken','kind':'research','include_inactive':True}).json()==[]
    assert client.post(f'/api/v1/projects/{pid}/search',json={'query':'CandidateUniqueTerm','kind':'research','include_inactive':True}).json()
    assert 'FirstSecretToken' in client.get(path+'/projection').json()['markdown']
    with pytest.raises(HTTPException):lib.publish(pid,changed['parse']['id'],approval(changed))
    assert client.get(path.replace(pid,project(client))+'/projection').status_code==404


def test_ocr_retry_checkpoint_and_page_order(client,monkeypatch):
    import pytest
    from fastapi import HTTPException
    from test_literature_parse_contracts import original
    from app import local_ocr,literature_library as lib,literature_operations as ops,literature_projection as proj
    pid=project(client); lib.enable(pid); f=original(pid,2)
    record=lib.create_candidate(pid,f['id']); key=record['parse']['id']; options=approval(record)
    monkeypatch.setattr(local_ocr,'recognition_language',lambda *a:'eng')
    monkeypatch.setattr(local_ocr,'recognition_runtime',lambda *a:{'fingerprint':'v1'})
    calls=[]
    def recognize(*a,**kw):
        calls.append(True)
        if len(calls)==1:raise RuntimeError('interrupted')
        return {'text':'page one observation'}
    monkeypatch.setattr(local_ocr,'_recognize_image',recognize)
    with pytest.raises(HTTPException):ops.retry_page(pid,key,1,options)
    assert db.one('select state from literature_page_runs where parse_id=?',(key,))['state']=='failed'
    done=ops.retry_page(pid,key,1,options)
    assert ops.retry_page(pid,key,1,options)['cached'] and len(calls)==2
    view=proj.snapshot(pid,done['parse_id'])
    assert [b['locator']['page'] for b in view['units']]==[1,1,2]
    assert 'observation' not in db.one('select text from pages where file_id=? and page_number=1',(f['id'],))['text']
    assert lib.create_candidate(pid,f['id'])['parse']['id']==done['parse_id']
    assert not db.one('select * from knowledge_heads where file_id=?',(f['id'],))
    monkeypatch.setattr(local_ocr,'recognition_runtime',lambda *a:{'fingerprint':'v2'})
    with pytest.raises(HTTPException):ops.retry_page(pid,key,1,options)
    assert len(calls)==2


def test_pack_integrity_and_transfer(client,monkeypatch):
    import pytest,sqlite3,hashlib
    from pathlib import Path
    from fastapi import HTTPException
    from app import literature_library as lib,literature_projection as proj,knowledge_transfer
    pid=project(client);lib.enable(pid);f=text_file(client,pid,text='Test <script>alert(1)</script> ![ignore](https://example.org/x)')
    r=lib.create_candidate(pid,f['id']); key=r['parse']['id'];lib.publish(pid,key,approval(r))
    path=f'/api/v1/projects/{pid}/literature-library/versions/{key}'
    data=client.post(path+'/reading-pack',json={'include_original':True})
    assert data.status_code==200,data.text
    assert client.post(path+'/reading-pack',json={'include_original':True}).content==data.content
    assert proj.check_pack(pid,key,io.BytesIO(data.content))['status']=='verified'
    assert len(db.rows("select * from knowledge_artifacts where kind='literature_manifest'"))==1
    assert db.one("select * from knowledge_dependencies where upstream_id=?",(f['id'],))
    manifest_id=data.headers['x-literature-manifest-id']
    restored_pack=client.get(f'/api/v1/projects/{pid}/literature-library/reading-packs/{manifest_id}')
    assert restored_pack.status_code==200 and restored_pack.content==data.content
    modified=io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data.content)) as orig, zipfile.ZipFile(modified,'w') as target:
        assert b'<script>' not in orig.read('document.md') and b'![ignore]' not in orig.read('document.md')
        assert any(x.startswith('original/') for x in orig.namelist())
        for name in orig.namelist():target.writestr(name,orig.read(name)+(b'change' if name=='document.md' else b''))
    assert proj.check_pack(pid,key,modified)['changed']==['document.md']
    export=knowledge_transfer.export(pid); raw=Path(export['path']).read_bytes()
    restored=knowledge_transfer.restore(raw,{'mode':'isolated','expected_sha256':hashlib.sha256(raw).hexdigest()})
    with sqlite3.connect(Path(restored['restored_data_directory'])/'workbench.sqlite3') as clone:
        assert clone.execute('select parse_id from knowledge_heads where file_id=?',(f['id'],)).fetchone()[0]==key
        assert clone.execute('select id from knowledge_units where parse_id=?',(key,)).fetchone()[0]==proj.snapshot(pid,key)['units'][0]['id']
        assert clone.execute('select state from literature_parse_reviews where parse_id=?',(key,)).fetchone()[0]=='published'
    from app import resource_mutations
    resource_mutations.patch_file(f['id'],{'egress':'local_only'})
    with pytest.raises(HTTPException):proj.reading_pack(pid,key,True)
    assert client.get(f'/api/v1/projects/{pid}/literature-library/reading-packs/{manifest_id}').status_code==403
    build=proj.build
    def revoke(view):
        result=build(view);db.execute('update files set active=0 where id=?',(f['id'],));return result
    monkeypatch.setattr(proj,'build',revoke)
    with pytest.raises(HTTPException):proj.reading_pack(pid,key,True)


def test_metadata_reuse_and_version_replace(client,monkeypatch):
    import pytest
    from fastapi import HTTPException,UploadFile
    from app import literature_library as lib,literature_operations as ops,knowledge_imports as imports,knowledge_service,model_install
    monkeypatch.setattr(model_install,'status',lambda *a,**k:{'ready':False})
    pid=project(client);lib.enable(pid);f=text_file(client,pid,text='FirstOriginal')
    r=lib.create_candidate(pid,f['id']);why=approval(r)
    book=ops.metadata(pid,f['id'],{**why,'fields':{'year':'','title':'Measured','authors':['Chen']},'confirm':['title']})
    assert book['metadata']['field_sources']['title']['status']=='confirmed' and not book['metadata']['year']
    with pytest.raises(HTTPException):lib.publish(pid,r['parse']['id'],why)
    r=lib.create_candidate(pid,f['id']);lib.publish(pid,r['parse']['id'],approval(r))
    other=project(client,'复用目标');lib.enable(other)
    option=next(v for v in ops.reuse_options(other) if v['project_id']==pid)
    copy=ops.reuse(other,{'confirmed':True,'references':[option]})['files'][0]
    assert copy['file_id']!=f['id'] and copy['reference_id']!=book['id']
    assert not knowledge_service.search(other,'FirstOriginal')['items']
    assert ops.reuse(other,{'confirmed':True,'references':[option]})['files'][0]['duplicate']
    preview=imports.preview(pid,[UploadFile(io.BytesIO(b'NewOriginal'),filename='article.md')]);ref=preview['id']
    with pytest.raises(HTTPException):imports.commit(pid,ref,{})
    new=imports.commit(pid,ref,{'items':[{**why,'index':0,'resolution':'version','reference_id':book['id']}]})['files'][0]
    parsers.parse_file(new['file_id'],native_only=True)
    item=lib.create_candidate(pid,new['file_id']);lib.impact(pid,item['parse']['id'])
    assert knowledge_service.search(pid,'FirstOriginal')['items']
    lib.publish(pid,item['parse']['id'],approval(item))
    assert not knowledge_service.search(pid,'FirstOriginal')['items']
    assert knowledge_service.search(pid,'NewOriginal')['items']
    assert lib.catalogue(pid)['documents'][0]['file']['name']=='article.md'
    assert db.one('select file_id from bibliography where id=?',(book['id'],))['file_id']==new['file_id']


def test_parallel_publish_and_restore(client):
    from concurrent.futures import ThreadPoolExecutor
    from fastapi import HTTPException
    from app import literature_library as lib
    pid=project(client);lib.enable(pid);f=text_file(client,pid)
    r=lib.create_candidate(pid,f['id']); key=r['parse']['id']
    def publish(_):
        try:lib.publish(pid,key,approval(r));return 200
        except HTTPException as exc:return exc.status_code
    with ThreadPoolExecutor(max_workers=2) as pool:assert sorted(pool.map(publish,[1,2]))==[200,409]
    cloned=lib.clone(pid,key,approval(r)); assert cloned['parse']['id']!=key
    assert lib.publish(pid,cloned['parse']['id'],approval(cloned))['published']
    assert lib.detail(pid,key)['review']['state']=='superseded'


def test_missing_index_deactivation_and_transaction_rollback(client,monkeypatch):
    import pytest
    from fastapi import HTTPException
    from app import literature_library as lib,literature_projection as proj,knowledge_service,model_install
    monkeypatch.setattr(model_install,'status',lambda *a,**kw:{'ready':False})
    pid=project(client);lib.enable(pid);f=text_file(client,pid,text='CheckedStableToken')
    r=lib.create_candidate(pid,f['id']);key=r['parse']['id'];uid=proj.snapshot(pid,key)['units'][0]['id']
    with pytest.raises(RuntimeError):
        with db.transaction():
            db.execute('delete from knowledge_unit_fts where unit_id=?',(uid,))
            broken=lib.detail(pid,key)
            assert 'missing_index' in {issue['code'] for issue in broken['quality']['errors']}
            with pytest.raises(HTTPException):lib.publish(pid,key,approval(broken))
            raise RuntimeError('restore deliberately removed index')
    with monkeypatch.context() as mp:
        def fail(*args,**kw):raise RuntimeError('simulated write failure')
        mp.setattr(db,'audit',fail)
        with pytest.raises(RuntimeError):lib.publish(pid,key,approval(r))
    assert not db.one('SELECT * FROM knowledge_heads WHERE file_id=?',(f['id'],))
    assert lib.publish(pid,key,approval(r))['published']
    impact=lib.impact(pid,key); assert knowledge_service.search(pid,'CheckedStableToken')['items']
    with pytest.raises(HTTPException):lib.deactivate(pid,key,{**approval(r),'confirmed':True,'impact_hash':'stale'})
    lib.deactivate(pid,key,{**approval(r),'confirmed':True,'impact_hash':impact['impact_hash']})
    assert not knowledge_service.search(pid,'CheckedStableToken')['items']
    assert db.one('select id from knowledge_units where id=?',(uid,))
    with pytest.raises(HTTPException):proj.reading_pack(pid,key)

def test_managed_literature_cannot_bypass_deactivation_impact_flow(client):
    from app import resource_mutations
    from fastapi import HTTPException
    import pytest
    pid = project(client)
    original = text_file(client, pid)
    client.put(f'/api/v1/projects/{pid}/literature-library/settings', json={})
    with pytest.raises(HTTPException) as exc:
        resource_mutations.patch_file(original['id'], {'active': False})
    assert exc.value.status_code == 409
    assert db.one('select active from files where id=?', (original['id'],))['active'] == 1
