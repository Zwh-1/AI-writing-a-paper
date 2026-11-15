"""Whole-paper chapter review retains rule strength and actual applicability."""
from test_workbench import client,project  # noqa: F401
from test_project_grounded_writing import add_rule
from app import db,rules
from app.writing_agent.paper_pipeline import review_rule_context


def test_review_passes_all_applicable_rules_with_strength_and_conditions(client):
    pid=project(client)
    global_id=add_rule(client,pid,'global','保留实际证据条件。')
    intro_id=add_rule(client,pid,'introduction','说明研究问题。')
    abstract_id=add_rule(client,pid,'abstract','概括研究范围。')
    recommend=client.post('/api/v1/projects/'+pid+'/rules',json={
        'scope':'introduction','statement':'可用问题引导开篇。','modality':'recommended',
        'conditions':{'field':'paper_type','op':'eq','value':'software_system','scope_note':'只约束绪论开篇。'}}).json()['id']
    package=rules.publish(pid);snapshot=db.one('SELECT * FROM rule_packages WHERE id=?',(package['id'],))
    context=review_rule_context(snapshot,{'id':'intro','kind':'introduction','title':'第一章 绪论'})
    assert {r['id'] for r in context}=={global_id,intro_id,recommend}
    assert abstract_id not in {r['id'] for r in context}
    row=next(r for r in context if r['id']==recommend)
    assert row['modality']=='recommended' and row['conditions']['scope_note']=='只约束绪论开篇。'
    assert all(r.get('applies_to') for r in context)


def test_composite_chapter_keeps_both_scopes_and_excludes_other_operations(client):
    pid=project(client)
    technical=add_rule(client,pid,'methodology','解释本项目实际相关技术。')
    literature=add_rule(client,pid,'literature_review','比较已读方法及限制。')
    compress=add_rule(client,pid,'global','压缩时保留条件。')
    db.execute('UPDATE rules SET operations=? WHERE id=?',(db.dumps(['compress']),compress))
    package=rules.publish(pid);snapshot=db.one('SELECT * FROM rule_packages WHERE id=?',(package['id'],))
    context=review_rule_context(snapshot,{'id':'mixed','kind':'literature','title':'第二章 相关技术与研究现状'},
        {'manifest':{'task_spec':{'operation':'generate'}}})
    assert {r['id'] for r in context}=={technical,literature}
    assert next(r for r in context if r['id']==technical)['applies_to']==[{'kind':'methodology','target':'本章“相关技术”部分'}]
