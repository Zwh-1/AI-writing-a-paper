"""Auxiliary index installation/removal preserves data and refuses active queues."""
from contextlib import closing
import sqlite3
from pathlib import Path
import subprocess
import sys

import pytest
from app import ai_cache_indexes as indexes


@pytest.fixture
def ledger(tmp_path):
    path=tmp_path/'cache-indexes.sqlite3'
    with closing(sqlite3.connect(path)) as c:
        c.executescript('''PRAGMA user_version=17;
            CREATE TABLE tasks(id TEXT PRIMARY KEY,status TEXT,project_id TEXT,payload TEXT);
            CREATE TABLE generation_runs(id TEXT PRIMARY KEY,project_id TEXT,task_id TEXT,status TEXT,manifest TEXT,created_at TEXT,cost REAL,reserved REAL);
            CREATE TABLE provider_attempts(id TEXT PRIMARY KEY,identity TEXT,updated_at TEXT);
            CREATE TABLE expense_evidence(id TEXT PRIMARY KEY,project_id TEXT,kind TEXT,run_id TEXT);
            CREATE TABLE generation_billing_group_runs(run_id TEXT PRIMARY KEY,group_id TEXT);
            CREATE TABLE audit(id INTEGER PRIMARY KEY,project_id TEXT,action TEXT,detail TEXT);
            INSERT INTO tasks VALUES('old-task','succeeded','p','{}');
            INSERT INTO generation_runs VALUES('old-run','p','old-task','completed','{}','2026-11-03T00:00:00Z',.01,0);''')
        c.commit()
    return path


def test_indexes_improve_lookup_and_remove_without_changing_history_or_version(ledger):
    with closing(sqlite3.connect(ledger)) as c:
        before=list(c.execute('SELECT * FROM generation_runs'))
        assert 'SCAN generation_runs' in indexes.inspect(c)['response_cache_lookup_query_plan']
        result=indexes.manage(c)
        assert set(indexes.INDEXES).issubset(result['indexes'])
        assert any('ai_cache_task_created' in line for line in result['response_cache_lookup_query_plan'])
        assert not any('TEMP B-TREE' in line for line in result['response_cache_lookup_query_plan'])
        for field,name in [('knowledge_cache_key','ai_cache_knowledge_key'),('outgoing_context_hash','ai_cache_outgoing_hash')]:
            plan=list(c.execute("EXPLAIN QUERY PLAN SELECT * FROM generation_runs WHERE project_id=? AND json_valid(manifest) AND json_extract(manifest,'$."+field+"')=? ORDER BY created_at DESC",('p','key')))
            assert any(name in row[3] for row in plan)
        plan=list(c.execute("EXPLAIN QUERY PLAN SELECT id,manifest FROM generation_runs WHERE task_id=? "
            "AND json_valid(manifest) AND json_extract(manifest,'$.agent_frame_hash')=? ORDER BY created_at DESC",('old-task','frame')))
        assert any('ai_cache_agent_frame' in row[3] for row in plan)
        assert indexes.manage(c)['user_version']==17
        assert list(c.execute('SELECT * FROM generation_runs'))==before
        assert not set(indexes.INDEXES)&set(indexes.manage(c,remove=True)['indexes'])
        assert list(c.execute('SELECT * FROM generation_runs'))==before
        assert c.execute('PRAGMA user_version').fetchone()[0]==17


@pytest.mark.parametrize('where,status',[('tasks','running'),('tasks','queued'),
    ('generation_runs','pending'),('generation_runs','sent')])
def test_active_work_prevents_all_index_mutations(ledger,where,status):
    with closing(sqlite3.connect(ledger)) as c:
        c.execute('UPDATE '+where+' SET status=?',(status,));c.commit()
        with pytest.raises(RuntimeError,match='idle'):
            indexes.manage(c)
        assert not set(indexes.INDEXES)&set(indexes.inspect(c)['indexes'])


def test_foreign_index_with_same_name_is_never_replaced_or_removed(ledger):
    with closing(sqlite3.connect(ledger)) as c:
        c.execute('CREATE INDEX ai_cache_task_created ON tasks(status)');c.commit()
        for remove in (False,True):
            with pytest.raises(RuntimeError,match='another definition'):
                indexes.manage(c,remove=remove)
            assert c.execute("SELECT tbl_name FROM sqlite_master WHERE name='ai_cache_task_created'").fetchone()[0]=='tasks'


def test_cli_check_is_readonly_and_does_not_create_a_missing_database(ledger,tmp_path):
    script=Path(__file__).resolve().parents[1]/'scripts/manage_ai_cache_indexes.py'
    before=ledger.read_bytes()
    result=subprocess.run([sys.executable,'-X','utf8',str(script),'--database',str(ledger),'--check'],capture_output=True,text=True)
    assert result.returncode==0 and 'SCAN generation_runs' in result.stdout
    assert ledger.read_bytes()==before
    missing=tmp_path/'missing.sqlite3'
    result=subprocess.run([sys.executable,'-X','utf8',str(script),'--database',str(missing),'--check'],capture_output=True,text=True)
    assert result.returncode!=0 and not missing.exists()


def test_cli_installs_projection_and_removes_it_without_changing_runs(ledger):
    script=Path(__file__).resolve().parents[1]/'scripts/manage_ai_cache_indexes.py'
    with closing(sqlite3.connect(ledger)) as c:
        before=list(c.execute('SELECT * FROM generation_runs'))
    for action in ('--install','--remove'):
        result=subprocess.run([sys.executable,'-X','utf8',str(script),'--database',str(ledger),action],capture_output=True,text=True)
        assert result.returncode==0,result.stderr
        with closing(sqlite3.connect(ledger)) as c:
            assert list(c.execute('SELECT * FROM generation_runs'))==before
            present=c.execute("SELECT 1 FROM sqlite_master WHERE name='expense_manifest_cache_v1'").fetchone()
            assert bool(present)==(action=='--install')


def test_budget_checks_use_covering_indexes_and_observe_current_holds(ledger):
    with closing(sqlite3.connect(ledger)) as c:
        indexes.manage(c)
        pending="SELECT g.id FROM generation_runs g LEFT JOIN generation_billing_group_runs m ON m.run_id=g.id WHERE g.project_id=? AND g.status NOT IN ('rejected','failed_before_send') AND m.run_id IS NULL AND (g.status IN ('pending','sent','outcome_unknown') OR g.cost IS NULL)"
        charge="SELECT g.id,g.cost,g.reserved,m.group_id FROM generation_runs g LEFT JOIN generation_billing_group_runs m ON m.run_id=g.id WHERE g.project_id=? AND g.status NOT IN ('rejected','failed_before_send') AND g.task_id IN (?)"
        assert any('COVERING INDEX ai_budget_' in row[3] for row in c.execute('EXPLAIN QUERY PLAN '+pending,('p',)))
        assert any('COVERING INDEX ai_budget_task_amounts' in row[3] for row in c.execute('EXPLAIN QUERY PLAN '+charge,('p','old-task')))
        assert list(c.execute(pending,('p',)))==[]
        c.execute("UPDATE generation_runs SET status='outcome_unknown',cost=NULL,reserved=.25 WHERE id='old-run'")
        assert list(c.execute(pending,('p',)))==[('old-run',)]
        assert list(c.execute(charge,('p','old-task')))==[('old-run',None,.25,None)]
        c.execute("UPDATE generation_runs SET status='completed',cost=.03,reserved=0 WHERE id='old-run'")
        assert list(c.execute(pending,('p',)))==[]
        assert list(c.execute(charge,('p','old-task')))==[('old-run',.03,0,None)]
