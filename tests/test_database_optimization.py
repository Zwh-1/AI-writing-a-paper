"""Generated-index cleanup preserves evidence and avoids wide graph reads."""
import sqlite3
import json
from pathlib import Path

import pytest

from app import db, knowledge_graph, project_map, project_navigation_index, security
from app.database_maintenance import prepare_generated_cleanup, prune_generated_navigation
from app.db_performance import install
from app.source_scope import generated_path
from app.writing_agent import repository
from test_writing_agent import env  # noqa: F401
from test_project_retrieval_v2 import capture


@pytest.mark.parametrize('path',[
    'frontend/.next-directory-verify/static/chunks/example.js',
    'ecosystem/tests/playwright-report/trace/assets/example.js',
    r'frontend\.next\server\bundle.js',
    'tests/test-results/output.json',
])
def test_generated_directories_are_recognized(path):
    assert generated_path(path)


@pytest.mark.parametrize('path',['src/logs/events.ts','src/external/client.ts',
    'src/buildInvoice.ts','src/next-service.ts','tests/business.test.ts'])
def test_business_paths_remain_in_scope(path):
    assert not generated_path(path)


def small_database():
    c=sqlite3.connect(':memory:');c.execute('PRAGMA foreign_keys=ON')
    c.executescript("""
        CREATE TABLE repository_snapshot_files(snapshot_id TEXT,relative_path TEXT);
        CREATE TABLE evidence_items(origin_type TEXT,origin_id TEXT,locator_json TEXT);
        CREATE TABLE project_reading_receipts(snapshot_id TEXT,relative_path TEXT);
        CREATE TABLE code_units(id TEXT PRIMARY KEY,snapshot_id TEXT,relative_path TEXT,kind TEXT,parser_version TEXT);
        CREATE TABLE code_edges(id TEXT PRIMARY KEY,snapshot_id TEXT,from_unit_id TEXT REFERENCES code_units(id),
            to_unit_id TEXT REFERENCES code_units(id),resolution_state TEXT,evidence_json TEXT);
        CREATE TABLE sources(id TEXT PRIMARY KEY,page_id TEXT,method TEXT);
        CREATE TABLE generation_runs(id TEXT PRIMARY KEY,project_id TEXT,task_id TEXT,status TEXT,manifest TEXT,created_at TEXT);
    """)
    for path in ['src/service.ts','test-results/output.js','playwright-report/report.js']:
        c.execute('INSERT INTO repository_snapshot_files VALUES(?,?)',('snap',path))
    for identity,path,kind in [('source','src/service.ts','function'),
        ('marker','test-results/output.js','file'),('generated','test-results/output.js','function'),
        ('protected','playwright-report/report.js','function')]:
        c.execute('INSERT INTO code_units VALUES(?,?,?,?,?)',(identity,'snap',path,kind,'test'))
    c.execute("INSERT INTO evidence_items VALUES(?,?,?)", ("code","snap",json.dumps({"path":"playwright-report/report.js"})))
    c.executemany('INSERT INTO code_edges VALUES(?,?,?,?,?,?)',[
        ('noise','snap','generated','source','resolved','original'),
        ('marker_noise','snap','marker','source','resolved','original'),
        ('incoming','snap','source','generated','resolved','original'),
        ('cited','snap','protected','source','resolved','original')])
    c.commit();return c


def test_cleanup_retains_cited_navigation_markers_and_incoming_evidence():
    with small_database() as c:
        c.execute('BEGIN IMMEDIATE')
        plan=prepare_generated_cleanup(c)
        assert plan['protected_files']==1 and plan['removable_units']==1
        assert plan['removable_edges']==2
        result=prune_generated_navigation(c)
        assert result=={'removed_edges':2,'removed_units':1,'retained_edges_with_excluded_target':1}
        assert {r[0] for r in c.execute('SELECT id FROM code_units')}=={'source','marker','protected'}
        assert c.execute("SELECT to_unit_id,resolution_state,evidence_json FROM code_edges WHERE id='incoming'").fetchone()==(None,'generated_target_excluded','original')
        assert list(c.execute('PRAGMA foreign_key_check'))==[]
        assert c.execute('SELECT count(*) FROM repository_snapshot_files').fetchone()[0]==3
        assert prepare_generated_cleanup(c)['removable_units']==0


def test_reading_receipts_protect_uncited_generated_navigation():
    with small_database() as c:
        c.execute("INSERT INTO project_reading_receipts VALUES('snap','test-results/output.js')")
        assert prepare_generated_cleanup(c)['removable_units']==0


@pytest.mark.parametrize('target',['code_units','CODE_UNITS'])
def test_cleanup_refuses_unknown_unit_references(target):
    with small_database() as c:
        c.execute('CREATE TABLE custom_unit_usage(unit_id TEXT REFERENCES '+target+'(id))')
        with pytest.raises(RuntimeError,match='Unrecognized'):
            prepare_generated_cleanup(c)


def test_cleanup_rolls_back_all_derived_changes():
    c=small_database();c.execute('BEGIN IMMEDIATE')
    prepare_generated_cleanup(c);prune_generated_navigation(c);c.rollback()
    assert c.execute('SELECT count(*) FROM code_units').fetchone()[0]==4
    assert c.execute('SELECT count(*) FROM code_edges').fetchone()[0]==4
    c.close()


def test_indexes_are_idempotent_and_file_checks_use_covering_index():
    with small_database() as c:
        install(c);install(c)
        plan=list(c.execute("EXPLAIN QUERY PLAN SELECT parser_version FROM code_units WHERE snapshot_id=? AND kind='file'",('snap',)))
        assert any('code_units_snapshot_files_v1' in r[3] for r in plan)
        c.execute('DROP INDEX code_units_snapshot_files_v1')
        c.execute('CREATE INDEX code_units_snapshot_files_v1 ON code_units(kind)')
        with pytest.raises(RuntimeError,match='different definition'):install(c)


def test_capture_excludes_generated_directories_and_retains_real_source(env):
    snap=capture(env,{
        'frontend/.next-directory-verify/server/chunk.js':'function unwantedBundle() {}',
        'tests/playwright-report/report.js':'function unwantedReport() {}',
        'src/logs/service.ts':'export function retainedBusinessLogic() { return true; }',
    })
    paths={r['relative_path'] for r in db.rows('SELECT relative_path FROM repository_snapshot_files WHERE snapshot_id=?',(snap['id'],))}
    assert 'src/logs/service.ts' in paths
    assert not any(generated_path(path) for path in paths)
    assert not project_map._allowed('tests/playwright-report/report.js')


def test_historical_generated_blob_is_not_loaded_by_navigation(env,monkeypatch):
    snap=env['snapshot']['id'];path='tests/playwright-report/report.js'
    sha=security.put_blob(b'function unwantedBundle() {}')
    db.execute('INSERT INTO repository_snapshot_files VALUES(?,?,?,?,?,?,?)',
        (snap,path,sha,'utf-8',None,'pending','{}'))
    read=repository.snapshot_text
    def guarded(file):
        assert file['relative_path']!=path
        return read(file)
    monkeypatch.setattr(repository,'snapshot_text',guarded)
    project_navigation_index.index_snapshot(env['pid'],snap)
    rows=db.rows('SELECT kind FROM code_units WHERE snapshot_id=? AND relative_path=?',(snap,path))
    assert rows==[{'kind':'file'}]
    assert db.one('SELECT parse_state FROM repository_snapshot_files WHERE snapshot_id=? AND relative_path=?',(snap,path))['parse_state']=='generated_excluded'
    assert project_navigation_index.index_snapshot(env['pid'],snap)['reused']
    monkeypatch.setattr(repository,'snapshot_text',read)
    assert repository.read(env['pid'],snap,path,1,1,True)['text']=='function unwantedBundle() {}'


def test_code_graph_fetches_only_selected_node_relations(env,monkeypatch):
    from app.writing_agent.common import state,update_state
    current=state(env['pid'])
    if current['target_snapshot_id']!=env['snapshot']['id']:
        update_state(env['pid'],current['revision'],target_snapshot_id=env['snapshot']['id'])
    real=db.rows;queries=[]
    def recorded(sql,args=()):
        if 'FROM code_edges' in sql:queries.append(sql)
        return real(sql,args)
    monkeypatch.setattr(db,'rows',recorded)
    result=knowledge_graph.code_projection(env['pid'])
    assert result['nodes']
    assert queries and all('from_unit_id IN' in sql and 'LIMIT 100' in sql for sql in queries)


@pytest.mark.parametrize('target',['code_edges','CODE_EDGES'])
def test_cleanup_refuses_unknown_edge_references_with_cascade(target):
    with small_database() as c:
        c.execute('CREATE TABLE custom_edge_usage(edge_id TEXT REFERENCES '+target+'(id) ON DELETE CASCADE)')
        c.execute("INSERT INTO custom_edge_usage VALUES('noise')")
        with pytest.raises(RuntimeError,match='Unrecognized'):
            prepare_generated_cleanup(c)
        assert c.execute('SELECT count(*) FROM custom_edge_usage').fetchone()[0]==1


@pytest.mark.parametrize('literal',["'FILE'","'f ile'"])
def test_index_definition_comparison_preserves_sql_literal_meaning(literal):
    with small_database() as c:
        c.execute("CREATE INDEX code_units_snapshot_files_v1 ON code_units(snapshot_id,parser_version) WHERE kind="+literal)
        with pytest.raises(RuntimeError,match='different definition'):install(c)


def test_unresolved_scope_index_accepts_invalid_json_and_is_used_for_lookup():
    with small_database() as c:
        c.execute("INSERT INTO generation_runs VALUES('invalid','p','other','outcome_unknown','not-json','2026-12-05')")
        c.commit()
        install(c)
        sql="SELECT id FROM generation_runs WHERE project_id=? AND (task_id IS NULL OR task_id!=?) AND status IN ('sent','pending','outcome_unknown') AND json_extract(CASE WHEN json_valid(manifest) THEN manifest ELSE '{}' END,'$.project_fact_scope_hash') IN (SELECT value FROM json_each(?)) ORDER BY created_at DESC LIMIT 1"
        args=('p','current','["scope"]')
        assert list(c.execute(sql,args))==[]
        assert any('project_fact_unresolved_scope_v1' in r[3] for r in c.execute('EXPLAIN QUERY PLAN '+sql,args))
