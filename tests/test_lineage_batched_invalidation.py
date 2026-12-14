from test_workbench import client,project,file,section
from test_project_skill_bundles import reading
from app import db,security,product_sources,knowledge_lineage


def test_reverse_product_map_matches_existing_point_queries(client):
    pid=project(client);original=file(client,pid,'采用案例分析方法。仅适用于单用户。')
    reading(pid,original)
    sid=db.one('SELECT id FROM sources WHERE file_id=?',(original['id'],))['id']
    fact=client.post(f'/api/v1/projects/{pid}/facts',json={'label':'事实','statement':'仅限当前样例。','source_ids':[sid]}).json()
    aid=db.uid();sha=security.put_blob(b'fixture result')
    refs=[{'type':'source','id':sid,'version':'1'},{'type':'fact','id':fact['id'],'version':'1'}]
    db.execute('INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)',(aid,pid,'fixture','test_run',sha,db.dumps({'source_refs':refs}),db.now()))
    db.execute('UPDATE facts SET artifact_id=? WHERE id=?',(aid,fact['id']))
    graph=product_sources.dependency_graph(pid)
    nodes=set(graph)|{('file',original['id']),('source',sid),('asset',aid),('unit','none')}
    for kind,identity in nodes:
        assert graph.get((kind,identity),set())==set(product_sources.dependents(pid,kind,identity))


def test_large_overlapping_and_cyclic_invalidation_reads_graph_once(client,monkeypatch):
    pid=project(client)
    with db.transaction():
        for index in range(400):
            db.execute('INSERT INTO knowledge_dependencies VALUES(?,?,?,?,?,?,?,?,?)',
                (db.uid(),pid,'observation',str(index+1),'1','observation',str(index),'1','derived_from'))
        db.execute('INSERT INTO knowledge_dependencies VALUES(?,?,?,?,?,?,?,?,?)',
            (db.uid(),pid,'observation','0','1','observation','400','1','derived_from'))
    reads=[];original=db.rows
    def counted(sql,args=()):reads.append(sql);return original(sql,args)
    monkeypatch.setattr(db,'rows',counted)
    result=knowledge_lineage.changed(pid,'observation','0','原文变化',related=[('observation','1'),('observation','2')])
    assert result['affected']==400
    assert len(reads)<45
    assert sum('FROM knowledge_dependencies WHERE project_id=?' in query for query in reads)==1
    event=db.one('SELECT * FROM knowledge_events WHERE id=?',(result['id'],))
    assert event['state']=='processed'
    assert len(db.loads(event['result_json'])['affected'])==401
