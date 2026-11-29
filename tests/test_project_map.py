from app import db,project_map
from app.writing_agent import repository
from test_writing_agent import env  # noqa: F401


def test_business_archive_directories_are_indexed_as_current_project_sources(env):
    path=env['root']/'backend/src/domain/archive/calculators/progress.ts'
    path.parent.mkdir(parents=True);path.write_text('export function progress(){ return "学业评估"; }\n',encoding='utf-8')
    snapshot=repository.capture(env['pid'],env['binding']['id'])
    files={row['relative_path'] for row in project_map.iter_files(env['pid'],snapshot['id'])}
    assert 'backend/src/domain/archive/calculators/progress.ts' in files
    assert repository.search(env['pid'],snapshot['id'],'学业评估')[0]['path']=='backend/src/domain/archive/calculators/progress.ts'


def test_snapshot_builds_persistent_map_and_search_skips_reindex(env,monkeypatch):
    snapshot=env['snapshot']
    state=project_map.overview(env['pid'],snapshot['id'])
    assert state['status']=='ready'
    assert state['file_count']==1
    assert any(row['category']=='source' for row in state['categories'])

    def unexpected_rebuild(*args,**kwargs):
        raise AssertionError('an unchanged ready snapshot must reuse its project map')
    monkeypatch.setattr(project_map,'index_snapshot',unexpected_rebuild)
    hits=repository.search(env['pid'],snapshot['id'],'enabled')
    assert hits and hits[0]['path']=='gate.ts'
    assert 'enabled' in hits[0]['text']
    view=project_map.snapshot_view(env['pid'],snapshot['id'],'enabled')
    assert view['items'][0]['relative_path']=='gate.ts'


def test_new_snapshot_reuses_full_text_for_identical_file_hashes(env):
    before=db.one('SELECT COUNT(*) AS n FROM project_map_contents')['n']
    snapshot=repository.capture(env['pid'],env['binding']['id'])
    state=project_map.overview(env['pid'],snapshot['id'])
    after=db.one('SELECT COUNT(*) AS n FROM project_map_contents')['n']
    assert state['status']=='ready'
    assert state['indexed_content_count']==0
    assert after==before


def test_changed_snapshot_gets_new_map_while_old_map_stays_pinned(env):
    old=env['snapshot']
    (env['root']/'gate.ts').write_text('export function freshMarker(){ return "new_marker"; }\n',encoding='utf-8')
    new=repository.capture(env['pid'],env['binding']['id'])
    assert any(hit['path']=='gate.ts' for hit in repository.search(env['pid'],new['id'],'new_marker'))
    assert any(hit['path']=='gate.ts' for hit in repository.search(env['pid'],old['id'],'enabled'))
    response=env['client'].get(f"/api/v1/projects/{env['pid']}/snapshots/{new['id']}/project-map")
    assert response.status_code==200,response.text
    assert response.json()['snapshot_id']==new['id']


def test_chinese_source_terms_are_searchable_in_persistent_full_text_index(env):
    (env['root']/'record-flow.py').write_text(
        'def approve_record():\n    return "学生通过管理员审批后进入电子档案"\n',encoding='utf-8')
    snapshot=repository.capture(env['pid'],env['binding']['id'])
    hits=repository.search(env['pid'],snapshot['id'],'管理员审批')
    assert any(hit['path']=='record-flow.py' for hit in hits)


def test_complete_package_fork_restores_project_map_search(env):
    from pathlib import Path
    from app import knowledge_transfer

    exported=knowledge_transfer.export(env['pid'])
    raw=Path(exported['path']).read_bytes()
    manifest,tables=knowledge_transfer.validate(raw)
    assert tables['project_map_contents']
    assert tables['project_map_files']

    restored=knowledge_transfer.restore(raw,{'mode':'fork','expected_sha256':exported['sha256']})

    assert not restored['foreign_key_errors']
    snapshot_id=restored['mapping'][env['snapshot']['id']]
    hits=repository.search(restored['project_id'],snapshot_id,'enabled')
    assert hits and hits[0]['path']=='gate.ts'
