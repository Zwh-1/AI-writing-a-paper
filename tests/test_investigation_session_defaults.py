"""Missing optional investigation fields must never break a workspace."""
import json
from test_workbench import client, project
from app import db, research_records


def test_topic_only_create_persists_complete_session_defaults(client):
    pid=project(client)
    response=client.post(f'/api/v1/projects/{pid}/investigations',json={'topic':'继续研究本节'})
    assert response.status_code==200,response.text
    record=response.json();data=record['data']
    assert data['file_ids']==[] and data['goal']=='quick_write' and data['section_id'] is None
    stored=db.loads(db.one('SELECT data FROM studio_records WHERE id=?',(record['id'],))['data'],{})
    assert stored['file_ids']==[] and stored['goal']=='quick_write'


def test_generic_record_creation_uses_same_investigation_defaults(client):
    pid=project(client);record=research_records.save(pid,'investigation',{'topic':'直接保存的主题'})
    assert record['data']['file_ids']==[]
    assert record['data']['goal']=='quick_write' and record['data']['section_id'] is None


def test_legacy_session_get_and_list_complete_shape_without_rewriting_history(client):
    pid=project(client);record=research_records.save(pid,'investigation',{'topic':'历史主题'})
    legacy=json.dumps({'topic':'历史主题','goal':'full_article'},ensure_ascii=False)
    db.execute('UPDATE studio_records SET data=? WHERE id=?',(legacy,record['id']))
    before=dict(db.one('SELECT data,revision FROM studio_records WHERE id=?',(record['id'],)))
    for version in ('v1','v2'):
        prefix=f'/api/{version}/projects/{pid}/investigations'
        for path,listing in [(prefix,True),(prefix+'/'+record['id'],False)]:
            response=client.get(path);assert response.status_code==200,response.text
            result=response.json();result=result['data'] if version=='v2' else result
            if listing and isinstance(result,dict):result=result['items']
            item=result[0] if listing else result
            assert item['data']['file_ids']==[] and item['data']['section_id'] is None
            assert item['data']['goal']=='full_article' and item['revision']==record['revision']
    after=dict(db.one('SELECT data,revision FROM studio_records WHERE id=?',(record['id'],)))
    assert after==before


def test_legacy_topic_only_update_keeps_identity_and_returns_defaults(client):
    pid=project(client);record=research_records.save(pid,'investigation',{'topic':'旧主题'})
    db.execute('UPDATE studio_records SET data=? WHERE id=?',('{"topic":"旧主题"}',record['id']))
    response=client.patch(f'/api/v1/projects/{pid}/investigations/'+record['id'],json={'revision':record['revision'],'topic':'新主题'})
    assert response.status_code==200,response.text
    updated=response.json();assert updated['id']==record['id'] and updated['revision']==record['revision']+1
    assert updated['data']['file_ids']==[] and updated['data']['goal']=='quick_write'


def test_defaults_do_not_accept_invalid_explicit_file_lists(client):
    pid=project(client)
    for value in [None,'not-a-list',{},[123]]:
        response=client.post(f'/api/v1/projects/{pid}/investigations',json={'topic':'研究范围','file_ids':value})
        assert response.status_code==422
