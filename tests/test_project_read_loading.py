"""Real HTTP boundaries remain correct with cached project reads and gzip."""
import json
from pathlib import Path
from fastapi.testclient import TestClient
from test_workbench import client, project
from app import db
from app.main import app, frontend


def test_v2_hits_keep_current_request_metadata(client):
    pid=project(client)
    first=client.get('/api/v2/projects/'+pid,headers={'X-Request-Id':'req-first'})
    second=client.get('/api/v2/projects/'+pid,headers={'X-Request-Id':'req-second'})
    assert first.headers['X-Read-Cache']=='miss'
    assert second.headers['X-Read-Cache']=='memory'
    assert first.json()['data']==second.json()['data']
    assert second.json()['meta']['request_id']=='req-second'
    assert second.headers['X-Request-Id']=='req-second'


def test_cache_never_bypasses_authentication(client):
    pid=project(client)
    client.get('/api/v2/projects/'+pid)
    with TestClient(app) as anonymous:
        response=anonymous.get('/api/v2/projects/'+pid)
        assert response.status_code==401
        assert response.json()['data'] is None


def test_background_database_commit_visible_on_next_get(client):
    pid=project(client)
    client.get('/api/v2/projects/'+pid)
    db.execute('UPDATE projects SET title=? WHERE id=?',('Background updated title',pid))
    response=client.get('/api/v2/projects/'+pid)
    assert response.json()['data']['title']=='Background updated title'
    assert response.headers['X-Read-Cache']=='miss'


def test_compression_wraps_the_final_v2_json(client):
    pid=project(client)
    value='compressible paragraph '*1000
    db.execute('UPDATE projects SET brief=? WHERE id=?',(db.dumps({'question':value}),pid))
    for _ in range(2):
        response=client.get('/api/v2/projects/'+pid,headers={'Accept-Encoding':'gzip'})
        assert response.status_code==200 and response.headers['Content-Encoding']=='gzip'
        assert response.json()['data']['brief']['question']==value
        assert response.json()['meta']['api_version']=='v2'
        assert int(response.headers['Content-Length'])<len(response.content)/4


def test_cache_status_is_authenticated_and_contains_no_connection_credentials(client):
    response=client.get('/api/v2/runtime/read-cache')
    assert response.status_code==200
    status=response.json()['data']
    assert 'memory_hits' in status and 'ttl_seconds' in status
    assert 'redis_url' not in status


def test_hashed_assets_are_immutable_but_html_revalidates(client):
    import re
    asset=next(p for p in (frontend/'assets').glob('*.js') if re.search(r'-[A-Za-z0-9_-]{8,}\.js$',p.name))
    assert client.get('/assets/'+asset.name).headers['Cache-Control']=='public, max-age=31536000, immutable'
    assert client.get('/').headers['Cache-Control']=='no-store'


def test_fast_fingerprints_match_legacy_json_edge_cases():
    from app.knowledge_units import input_digest, digest
    values=[{'text':'汉字\n\t\u0001\u2028😀','items':[None,True,False,-2**63,2**64-1]},
            {'float':1.0}, {'large':2**70}, {1:'integer key'}, ['\ud800'], {'tuple':(1,'x')}]
    for value in values:
        try: expected=digest(value)
        except UnicodeEncodeError:
            import pytest
            with pytest.raises(UnicodeEncodeError):input_digest(value)
        else:assert input_digest(value)==expected


def test_light_file_list_does_not_wait_for_summary_revalidation(client,monkeypatch):
    from app import main
    pid=project(client)
    stamp=db.now()
    db.execute('INSERT INTO files(id,project_id,name,sha256,extension,size,created_at) VALUES(?,?,?,?,?,?,?)',
               ('file-light',pid,'light.txt','hash','.txt',10,stamp))
    def forbidden(*args,**kwargs):
        raise AssertionError('File visibility must not await deep summary validation')
    monkeypatch.setattr(main.material_summary,'batch_status',forbidden)
    response=client.get('/api/v2/projects/'+pid+'/files?include_summary_state=false')
    assert response.status_code==200
    item=response.json()['data']['items'][0]
    assert item['id']=='file-light' and item['summary_state']=='loading'
    assert 'parse_quality' in item
