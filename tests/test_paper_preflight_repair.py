"""Regressions for real preflight failures after source reparsing."""
import pytest
from fastapi import HTTPException
from app import db, paper_study, paper_writing, project_retrieval_overview
from app.writing_agent import evidence, contracts
from app.writing_agent.common import state
from test_writing_agent import env
from test_workbench import client
from test_project_retrieval_v2 import research
from test_paper_plans import setup_plan, raw_plan


def test_replaced_source_is_not_an_egress_revocation(env):
    old=research(env,'旧观察：不可转让凭证');new=research(env,'重新解析后的不可转让凭证原文')
    db.set_setting('document_observation_supersessions',{old['origin_id']:{'replacement_source_id':new['origin_id'],'reason':'pdf_layout_reparse'}})
    with pytest.raises(HTTPException) as caught:evidence.get(env['pid'],old['id'],remote=True)
    assert caught.value.status_code==409
    assert caught.value.detail['code']=='SOURCE_REPLACED'
    assert caught.value.detail['replacement_source_id']==new['origin_id']
    assert evidence.get(env['pid'],new['id'],remote=True)['version_current']
    fid=old['payload']['file_id'];db.execute("UPDATE files SET egress='local_only' WHERE id=?",(fid,))
    with pytest.raises(HTTPException) as caught:evidence.get(env['pid'],old['id'],remote=True)
    assert caught.value.status_code==403 and caught.value.detail['code']=='SOURCE_ACCESS_REVOKED'


def test_preflight_explains_replacement_and_keeps_gate(env):
    old=research(env);new=research(env,'已更新原文')
    db.set_setting('document_observation_supersessions',{old['origin_id']:{'replacement_source_id':new['origin_id']}})
    contracts.save_contract(env['pid'],env['sid'],{'goal':'核对当前来源','evidence_ids':[old['id']]},state(env['pid'])['revision'])
    report=paper_writing.preflight(env['pid'])
    assert not report['can_start']
    assert any('指定依据已更新或过期' in s for s in report['blockers'])
    assert not any('来源访问受阻' in s for s in report['blockers'])


def test_explicit_evidence_with_changed_content_still_blocks(env):
    item=research(env);db.execute('UPDATE sources SET text=? WHERE id=?',('不同版本原文',item['origin_id']))
    contracts.save_contract(env['pid'],env['sid'],{'goal':'核对版本','evidence_ids':[item['id']]},state(env['pid'])['revision'])
    chapter=project_retrieval_overview.overview(env['pid'])['sections'][0]
    assert chapter['assessment']['status']=='blocked_access'
    assert chapter['assessment']['blocker'][0]['reason']['code']=='EVIDENCE_STALE'


def test_accepted_descriptive_test_scope_does_not_request_fake_measurements(client):
    def raw(sid):
        data=raw_plan(sid);data['nodes'][0].update(kind='results',title='测试设计与验证现状',purpose='说明测试定义与尚未取得的执行记录')
        return data
    pid,sid,plan=setup_plan(client,raw)
    report=paper_study.study(pid)
    assert report['chapters'][0]['design_only']
    risks={r['code']:r for r in report['risks']}
    assert risks['results_design_only']['level']=='info'
    assert 'results_without_facts' not in risks
    assert report['inventory']['measured_facts']==0


def test_measured_result_task_keeps_missing_fact_warning(client):
    def raw(sid):
        data=raw_plan(sid);data['nodes'][0]['kind']='results';data['requirements']=[{'id':'r1','question':'实测依据','source_types':['execution'],'required':True}]
        data['tasks'][0].update(assertion='result',evidence_requirement_ids=['r1'])
        return data
    pid,sid,plan=setup_plan(client,raw)
    report=paper_study.study(pid)
    assert not report['chapters'][0]['design_only']
    assert 'results_without_facts' in {r['code'] for r in report['risks']}


def test_fact_with_artifact_is_not_reported_as_unsourced(env):
    pid=env['pid'];aid=db.uid()
    db.execute('INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)',(aid,pid,'源码核对记录','note',None,'{}',db.now()))
    db.execute('INSERT INTO facts(id,project_id,label,statement,status,verification,source_ids,artifact_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)',(db.uid(),pid,'静态核对','只证明实现结构，不代表实测通过','observed','artifact_linked','[]',aid,db.now(),db.now()))
    report=paper_study.study(pid)
    assert report['inventory']['facts_without_source']==0
    assert 'fact_without_source' not in {r['code'] for r in report['risks']}


def test_metadata_match_does_not_hide_unconfirmed_bibliographic_fields(env):
    pid=env['pid'];metadata={'title':'原文已匹配的文献','_bibliographic_check':{'unconfirmed_fields':['pages']}}
    db.execute('INSERT INTO bibliography(id,project_id,metadata,verification,created_at) VALUES(?,?,?,?,?)',(db.uid(),pid,db.dumps(metadata),'metadata_matched',db.now()))
    report=paper_study.study(pid)
    assert report['inventory']['references_with_field_gaps']==1
    assert 'reference_field_gaps' in {r['code'] for r in report['risks']}
