"""Local request gates avoid unrelated candidates; full gates remain authoritative."""
from copy import deepcopy
import pytest
from fastapi import HTTPException
from test_workbench import client
from test_writing_validation_cache import manifest_fixture
from test_paper_recovery_preparation_performance import recovery_fixture
from app import db,documents,paper_writing as paper,tasks,paper_review_identity


def test_request_scope_only_walks_relevant_candidates_but_full_gate_walks_all(monkeypatch,tmp_path):
    source={'paper_sections':[{'section_id':'a','manifest':{}},{'section_id':'b','manifest':{}},{'section_id':'c','manifest':{}}]}
    task,_=recovery_fixture(monkeypatch,tmp_path,source,[{'section_id':'b'}])
    seen=[];monkeypatch.setattr(paper,'validate_item',lambda pid,item:seen.append(item['section_id']))
    paper.validate_request(task,candidate_section_ids={'b'})
    assert seen==['b']
    seen.clear();paper.validate_request(task)
    assert seen==['a','b','c']


def test_selected_candidate_permissions_are_still_enforced(monkeypatch,tmp_path):
    task,_=recovery_fixture(monkeypatch,tmp_path,{'paper_sections':[{'section_id':'a','manifest':{}}]},
        [{'section_id':'b'}])
    def validate(pid,item):
        if item['section_id']=='b':raise HTTPException(403,'permission revoked')
    monkeypatch.setattr(paper,'validate_item',validate)
    with pytest.raises(HTTPException):paper.validate_request(task,candidate_section_ids={'b'})
    with pytest.raises(HTTPException):paper.validate_request(task)


def test_shared_original_is_hashed_once_per_whole_candidate_gate_and_next_gate_is_fresh(client,monkeypatch):
    pid,original,manifest=manifest_fixture(client)
    document=documents.text_document('仅保留有原文支持的条件。')
    item={'document':document,'text':documents.plain(document),
        'manifest':{'file_ids':[original['id']],'writing_state':manifest}}
    task=tasks.enqueue(pid,'write_paper',{})
    db.execute('UPDATE tasks SET result=? WHERE id=?',
        (db.dumps({'paper_sections':[{**deepcopy(item),'section_id':str(n)} for n in range(4)]}),task['id']))
    monkeypatch.setattr(paper,'validate_snapshot',lambda task:None)
    monkeypatch.setattr(paper,'revision_source',lambda task:None)
    queries=[];old=db.rows
    def counted(sql,args=()):
        if sql.startswith('SELECT id,text,method,locator FROM sources WHERE file_id='):queries.append(args[0])
        return old(sql,args)
    monkeypatch.setattr(db,'rows',counted)
    paper.validate_request(task)
    assert queries==[original['id']]
    db.execute('UPDATE sources SET text=text||? WHERE file_id=?',('更新实际原文',original['id']))
    with pytest.raises(HTTPException):paper.validate_request(task)
    assert queries==[original['id'],original['id']]


def test_review_identity_ignores_execution_metrics_but_preserves_text_and_read_ranges():
    row={'section_id':'s','document':{'content':[]},'text':'原文',
        'manifest':{'knowledge_read_scopes':{'u':{'char_start':0,'char_end':4}},'writing_task_id':'old'},
        'writing_quality':{'duration_ms':10,'hash':'old','semantic':{'status':'checked','coverage_complete':True}}}
    changed=deepcopy(row);changed['manifest']['writing_task_id']='new';changed['writing_quality']['duration_ms']=999
    changed['writing_quality']['hash']='new'
    assert paper_review_identity.candidate_input(row)==paper_review_identity.candidate_input(changed)
    changed['manifest']['knowledge_read_scopes']['u']['char_end']=2
    assert paper_review_identity.candidate_input(row)!=paper_review_identity.candidate_input(changed)
