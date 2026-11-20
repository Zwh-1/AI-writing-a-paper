"""Delivery deadlines and smaller requests preserve ownership and provenance."""
from copy import deepcopy
import time
import pytest
from fastapi import HTTPException
from test_workbench import client, project
from app import db, tasks, provider, paper_delivery_policy as delivery
from app.ai_runtime.policy import frozen


def root(client, **extra):
    pid=project(client)
    task=tasks.enqueue(pid,'write_paper',{'delivery_mode':'one_day','budget_limit':10,**extra})
    return task


def test_new_mode_freezes_server_deadline_and_small_context_policy(client):
    task=root(client,delivery_policy={'deadline_at':99999999999})
    value=delivery.policy(task)
    assert value['deadline_at']==value['started_at']+86400
    assert value['root_task_id']==task['id']
    assert frozen(task)['writing_flow_policy']['context_mode']=='hierarchical_v1'
    assert frozen(task)['writing_flow_policy']['max_revision_rounds']==1
    execution=db.one('SELECT task_deadline_at FROM ai_task_execution WHERE task_id=?',(task['id'],))
    assert execution['task_deadline_at']==value['deadline_at']


def test_standard_tasks_and_historical_protocols_remain_unmodified(client):
    pid=project(client)
    task=tasks.enqueue(pid,'write_paper',{'budget_limit':10})
    assert delivery.policy(task) is None
    original={'max_output_tokens':12000,'context_limit':200000}
    assert delivery.effective_config(task,original,review=True)==original
    manifest={'request_options':{'max_output_tokens':10000}}
    assert delivery.request_manifest(task,manifest,'semantic_review')==manifest
    assert delivery.format_attempts(task,5)==5


@pytest.mark.parametrize('value',[None,False,1,'fast',{},[]])
def test_invalid_mode_is_rejected(value):
    with pytest.raises(HTTPException):delivery.mode(value)


def test_derived_review_keeps_original_deadline_even_after_resume(client):
    task=root(client)
    before=delivery.policy(task)
    child=tasks.enqueue(task['project_id'],'write_paper_review',{'source_task_id':task['id']})
    assert delivery.policy(child)==before
    db.execute("UPDATE tasks SET status='queued',attempt=attempt+1 WHERE id=?",(task['id'],))
    current=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    assert delivery.policy(current)==before
    delivery.check(current,before['deadline_at']-.01)
    with pytest.raises(TimeoutError):delivery.check(current,before['deadline_at'])
    db.execute('UPDATE tasks SET cancel_requested=1 WHERE id=?',(task['id'],))
    with pytest.raises(InterruptedError):delivery.check(child,before['started_at']+1)


def test_caller_cannot_create_deadline_on_unrelated_task(client):
    pid=project(client)
    with pytest.raises(HTTPException):
        tasks.enqueue(pid,'support_check',{'delivery_policy':{'deadline_at':99999999999}})


def test_request_limits_are_applied_to_actual_provider_configuration(client):
    task=root(client)
    db.set_setting('provider',{**provider.config(),'context_limit':100000,'max_output_tokens':16000})
    original={'request_options':{'max_output_tokens':12000}}
    meta=delivery.request_manifest(task,original,'discourse_review')
    effective=provider.apply_request_options(provider.config(),meta['request_options'])
    assert effective['max_output_tokens']==6144
    assert effective['context_limit']==80000
    assert original=={'request_options':{'max_output_tokens':12000}}
    with provider.request_scope(effective,'synthetic'):
        assert delivery.request_manifest(task,meta,'discourse_review')==meta
    assert provider.apply_request_options(provider.config(),{'context_limit':200000})['context_limit']==100000
    with pytest.raises(ValueError):provider.apply_request_options(provider.config(),{'context_limit':True})


def test_context_projection_preserves_exact_sources_and_explicit_dependencies(client):
    task=root(client)
    request={'section':{'kind':'implementation','dependencies':'["needed"]'},
        'sources':[{'id':'s','text':'原文否定：没有执行测试。'}],
        'paper_draft_sections':[{'section_id':'needed','text':'必要前提'},
                                {'section_id':'unrelated','text':'无关正文'*200}],
        'related_sections':[{'id':'pinned','scope':'full_required_dependency','text':'必须阅读'}]}
    before=deepcopy(request)
    projected=delivery.scope_context(task,request)
    assert request==before
    assert projected['sources']==before['sources']
    assert [row['section_id'] for row in projected['paper_draft_sections']]==['needed']
    assert projected['related_sections']==before['related_sections']
    assert projected['delivery_context_scope']['global_coherence_checked'] is False
    for kind in ('abstract','abstract_en','conclusion'):
        summary=deepcopy(request);summary['section']['kind']=kind
        assert delivery.scope_context(task,summary)==summary


def test_closing_window_does_not_reset_at_new_attempt(client):
    task=root(client)
    p=delivery.policy(task)
    state=delivery.status(task,{'paper_sections':[{'section_id':'a','delivery_review':{'status':'pending'}}]},p['deadline_at']-1)
    assert state['closing_only'] and state['remaining_seconds']==1
    assert state['pending_section_ids']==['a']
    assert state['time_guaranteed'] is False
    assert delivery.optional_allowed(task,p['deadline_at']-1) is False


def test_modified_frozen_policy_is_not_silently_accepted(client):
    task=root(client)
    body=db.loads(task['payload']);body['delivery_policy']['review_output_tokens']=99999
    task['payload']=db.dumps(body)
    with pytest.raises(HTTPException):delivery.policy(task)


def test_delivered_time_stays_fixed_after_deadline(client):
    task=root(client);p=delivery.policy(task)
    output={'paper_hash':'current','delivery_export':{'status':'completed','paper_hash':'current',
        'completed_at':p['started_at']+3600}}
    view=delivery.status(task,output,p['deadline_at']+3600)
    assert view['completed'] and not view['deadline_exceeded']
    assert view['elapsed_seconds']==3600
    output['paper_hash']='changed'
    assert not delivery.status(task,output,p['deadline_at']+3600)['completed']


def test_later_author_review_of_a_delivered_paper_does_not_inherit_expired_cycle(client):
    task=root(client)
    db.execute('UPDATE tasks SET result=? WHERE id=?',(db.dumps({'paper_hash':'done',
        'delivery_export':{'status':'completed','paper_hash':'done'}}),task['id']))
    child=tasks.enqueue(task['project_id'],'write_paper_review',{'source_task_id':task['id']})
    assert delivery.policy(child) is None
    assert delivery.policy(task)['root_task_id']==task['id']
