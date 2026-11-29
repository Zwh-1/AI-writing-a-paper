"""Independent writing must discover originals without historical synthesis."""
from test_workbench import client,project,section
from app import db,tasks,task_transitions,knowledge_router,document_preparation,product_service
from app import writing_retrieval,writing_isolation


def isolated(monkeypatch,pid):
    task=tasks.enqueue(pid,'write_paper',{'independent_regeneration':True})
    monkeypatch.setattr(task_transitions,'active_owner',lambda:{'id':task['id'],'project_id':pid})
    return task


def test_independent_library_bypasses_enabled_historical_wiki(client,monkeypatch):
    pid=project(client);sid=section(client,pid);isolated(monkeypatch,pid)
    db.set_setting('graph_wiki_enabled:'+pid,True)
    originals={'sources':[],'knowledge_units':[{'text':'原件逐字内容'}],'gaps':[]}
    monkeypatch.setattr(document_preparation,'prepare',lambda *a,**k:originals)
    def forbidden(*a,**k):raise AssertionError('Historical Wiki discovery must not run')
    monkeypatch.setattr(knowledge_router,'query',forbidden)
    assert knowledge_router.prepare_writing(pid,'原件问题',sid) is originals
    assert db.setting('graph_wiki_enabled:'+pid) is True


def test_independent_discovery_does_not_open_historical_products(client,monkeypatch):
    pid=project(client);sid=section(client,pid);isolated(monkeypatch,pid)
    def forbidden(*a,**k):raise AssertionError('Historical generated products must not be opened')
    monkeypatch.setattr(product_service,'content',forbidden)
    result=writing_retrieval.search(pid,sid,'旧产物',channels=['products'])
    assert result['items']==[] and result['total_candidates']==0


def test_execution_records_and_originals_remain_available_but_cached_facts_do_not():
    for origin,kind in [('code','code_observation'),('source','literature'),
                        ('knowledge_unit','material_observation'),('artifact','test_run')]:
        assert writing_isolation.original_evidence({'origin_type':origin,'kind':kind})
    for origin,kind in [('fact','fact'),('artifact','figure'),('analysis','analysis')]:
        assert not writing_isolation.original_evidence({'origin_type':origin,'kind':kind})


def test_independent_guidance_excludes_draft_and_keeps_original_policy(client,monkeypatch):
    from test_workbench import file
    from app import material_policy
    pid=project(client)
    draft=file(client,pid,'旧稿不能进入新论文上下文。')
    db.execute("UPDATE files SET role='draft' WHERE id=?",(draft['id'],))
    db.execute("INSERT INTO file_usage_additions(file_id,usage,note,created_at) VALUES(?,?,?,?)",(draft['id'],'writing_guidance','原作者上传',db.now()))
    original=db.one('SELECT * FROM files WHERE id=?',(draft['id'],))
    assert material_policy.source_context(original,'guidance')['allowed_for_intent']
    isolated(monkeypatch,pid)
    assert not material_policy.source_context(original,'guidance')['allowed_for_intent']
    assert not writing_isolation.original_evidence({'origin_type':'source','payload':{'file_id':draft['id']}})
    assert db.one('SELECT role FROM files WHERE id=?',(draft['id'],))['role']=='draft'
    assert db.one('SELECT usage FROM file_usage_additions WHERE file_id=?',(draft['id'],))['usage']=='writing_guidance'


def test_independent_materials_do_not_reuse_historical_reading_interpretations(client,monkeypatch):
    from test_workbench import file
    from app import document_reading,guidance_preparation,parsers
    pid=project(client);sid=section(client,pid)
    original=file(client,pid,'可以重新读取原件，不复用旧阅读解释。')
    document_reading.create(pid,{'file_id':original['id'],'section_id':sid,'question':'旧研究解释'})
    guidance=file(client,pid,'原始教师指导')
    db.execute("UPDATE files SET role='rules' WHERE id=?",(guidance['id'],))
    document_reading.create(pid,{'file_id':guidance['id'],'section_id':sid,'question':'旧指导解释','intent':'guidance'})
    def forbidden(*a,**k):raise AssertionError('Historical reading interpretations must not be reused')
    isolated(monkeypatch,pid)
    monkeypatch.setattr(document_reading,'context',forbidden)
    monkeypatch.setattr(parsers,'search',lambda *a,**k:[])
    result=document_preparation.prepare(pid,'新问题',sid,findings={'items':[]})
    assert result['document_readings']==[]
    assert guidance_preparation.prepare(pid,sid,'新问题')['readings']==[]
