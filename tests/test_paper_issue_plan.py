from copy import deepcopy
import pytest
from test_workbench import client
from test_paper_delivery_policy import root
from app import db,paper_issue_plan as issues,tasks


def test_exact_duplicate_findings_keep_blocker_and_both_originals(client):
    task=root(client)
    first={'kind':'argument','paragraph_index':2,'message':'结论超过来源范围','repair_query':'检查范围','severity':'warning'}
    second={**first,'severity':'blocker','method':'independent_review'}
    original=deepcopy([first,second])
    result=issues.coalesce(task,{'id':'s'},[first,second])
    assert len(result)==1 and result[0]['severity']=='blocker'
    assert result[0]['original_findings']==original
    assert [first,second]==original


def test_distinct_claims_and_required_rule_findings_do_not_collapse(client):
    task=root(client)
    base={'kind':'argument','paragraph_index':1,'message':'依据不足'}
    result=issues.coalesce(task,{'id':'s'},[{**base,'claim_id':'a'},{**base,'claim_id':'b'},
        {**base,'kind':'rule_application','rule_id':'mandatory'}])
    assert len(result)==3


def test_incomplete_checks_cannot_clear_previous_issues_or_claim_quality_pass(client):
    task=root(client)
    db.execute("UPDATE tasks SET status='running' WHERE id=?",(task['id'],))
    section={'id':'s'};finding={'kind':'argument','message':'尚缺证据','severity':'blocker'}
    issues.record(task,section,{'paragraphs':['原稿']},[finding],True)
    issues.record(task,section,{'paragraphs':['改稿']},[],False)
    book=db.setting('paper_issue_plan:'+task['id'])
    assert next(iter(book['sections']['s']['issues'].values()))['state']=='open'
    assert book['sections']['s']['quality_passed'] is False
    db.execute('UPDATE tasks SET attempt=attempt+1 WHERE id=?',(task['id'],))
    with pytest.raises(InterruptedError):issues.record(task,section,{},[],True)
