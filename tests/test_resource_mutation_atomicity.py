"""Rejected edits never leave source histories or derived evidence half-written."""
import pytest
from test_workbench import client,project,file
from app import db,parsers


def snapshot():
    tables=('files','pages','sources','source_fts','facts','fact_revisions','evidence_items','audit')
    return {table:db.rows('SELECT * FROM '+table+' ORDER BY rowid') for table in tables}


@pytest.mark.parametrize('target',['file','page','fact'])
def test_invalid_multi_field_edit_changes_no_records(client,target):
    pid=project(client)
    original=file(client,pid)
    fact=client.post(f'/api/v1/projects/{pid}/facts',json={'label':'原标签','statement':'原事实'}).json()
    page=db.one('SELECT id FROM pages WHERE file_id=?',(original['id'],))
    path,body={
        'file':(f"/api/v1/files/{original['id']}",{'role':'rules','egress':'INVALID'}),
        'page':(f"/api/v1/pages/{page['id']}",{'transcript':'不得部分写入的转录','review_state':'reviewed','review_note':[]}),
        'fact':(f"/api/v1/facts/{fact['id']}",{'label':'不得部分写入的标签','statement':[]}),
    }[target]
    before=snapshot()
    response=client.patch(path,json=body)
    assert response.status_code==422,response.text
    assert snapshot()==before


@pytest.mark.parametrize('target',['file','page','fact'])
def test_late_derived_write_failure_rolls_back_the_edit(client,monkeypatch,target):
    from app import reference_knowledge
    from app.writing_agent import evidence
    pid=project(client);original=file(client,pid)
    fact=client.post(f'/api/v1/projects/{pid}/facts',json={'statement':'原事实'}).json()
    page=db.one('SELECT id FROM pages WHERE file_id=?',(original['id'],))
    def failure(*args,**kwargs):raise RuntimeError('synthetic late derived failure')
    monkeypatch.setattr(evidence if target=='fact' else reference_knowledge,'sync_fact' if target=='fact' else 'sync_document',failure)
    path,body={
        'file':(f"/api/v1/files/{original['id']}",{'role':'rules'}),
        'page':(f"/api/v1/pages/{page['id']}",{'transcript':'尚未提交的原页转录','review_state':'reviewed'}),
        'fact':(f"/api/v1/facts/{fact['id']}",{'label':'新的标签','statement':'新的事实'}),
    }[target]
    before=snapshot()
    with pytest.raises(RuntimeError,match='synthetic late'):
        client.patch(path,json=body)
    assert snapshot()==before


def test_successful_fact_edit_has_one_revision_and_repeated_transcript_is_idempotent(client):
    pid=project(client)
    fact=client.post(f'/api/v1/projects/{pid}/facts',json={'statement':'原事实'}).json()
    saved=client.patch(f"/api/v1/facts/{fact['id']}",json={'label':'新标签','statement':'新事实','status':'implemented'})
    assert saved.status_code==200,saved.text
    assert saved.json()['revision']==fact['revision']+1
    assert db.one('SELECT COUNT(*) n FROM fact_revisions')['n']==1
    original=file(client,pid)
    page=db.one('SELECT id FROM pages WHERE file_id=?',(original['id'],))
    for _ in range(2):
        response=client.patch(f"/api/v1/pages/{page['id']}",json={'transcript':'同一人工转录','review_state':'reviewed'})
        assert response.status_code==200,response.text
    assert db.one("SELECT COUNT(*) n FROM sources WHERE page_id=? AND method='manual'",(page['id'],))['n']==1
    assert db.one('SELECT text FROM pages WHERE id=?',(page['id'],))['text'].count('同一人工转录')==1


@pytest.mark.parametrize('encoding,delimiter',[('gb18030',','),('utf-8-sig',';'),('utf-16','\t')])
def test_statistics_use_the_registered_csv_dialect(client,encoding,delimiter):
    pid=project(client)
    raw=f'姓名{delimiter}成绩\n张三{delimiter}87\n李四{delimiter}92\n'.encode(encoding)
    original,_=parsers.register_file(pid,'成绩.csv',raw,'data')
    parsers.parse_file(original['id'])
    response=client.post(f'/api/v1/projects/{pid}/analysis',json={'file_id':original['id']})
    assert response.status_code==200,response.text
    result=response.json()
    assert result['rows']==2 and result['columns']==['姓名','成绩']
    assert result['statistics']['成绩']['mean']==89.5


def test_task_pages_have_real_totals_and_stable_cursors(client):
    pid=project(client)
    stamp=db.now()
    with db.transaction():
        for _ in range(105):
            db.execute('INSERT INTO tasks(id,project_id,kind,payload,created_at,updated_at) VALUES(?,?,?,?,?,?)',
                       (db.uid(),pid,'parse','{}',stamp,stamp))
    path=f'/api/v2/tasks?project_id={pid}&summary=true&active_only=true&limit=40'
    first=client.get(path).json()['data']
    assert first['total']==105 and len(first['items'])==40 and first['next_cursor']
    rows=list(first['items']);cursor=first['next_cursor']
    while cursor:
        response=client.get(path+'&cursor='+cursor)
        assert response.status_code==200,response.text
        result=response.json()['data'];rows.extend(result['items']);cursor=result['next_cursor']
    assert len(rows)==len({row['id'] for row in rows})==105
    assert isinstance(client.get(f'/api/v1/tasks?project_id={pid}').json(),list)
    assert client.get(path+'&cursor=malformed').status_code==422
