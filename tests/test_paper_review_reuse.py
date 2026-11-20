"""Unchanged chapter reviews survive new tasks and unrelated manuscript edits."""
from copy import deepcopy

import pytest
from fastapi import HTTPException

from test_workbench import client,file  # noqa: F401
from test_ai_runtime import live_task  # noqa: F401
from test_paper_writing import manuscript,finish  # noqa: F401
from test_paper_review_coverage import inner,envelope
from app import db,documents,paper_writing,provider,tasks
from app.ai_runtime import policy
from app.writing_agent import evidence,paper_pipeline
from app.writing_agent.common import unblob


def new_review(env,sections,*,force=False,paper_hash='current-review'):
    profile_id=paper_writing.review_profile(env['pid'],'primary')
    body={'profile_id':profile_id,'paper_hash':paper_hash}
    task=tasks.enqueue(env['pid'],'agent_paper_review',{**body,'force_review':force})
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],))
    task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    result=paper_pipeline.review(task,body,sections)
    calls=db.rows('SELECT * FROM generation_runs WHERE task_id=?',(task['id'],))
    chunks=[row for row in calls if db.loads(row['manifest'],{}).get('stage')=='paper_chunk']
    return task,result,chunks,calls


def fresh_sections(env):
    _,output=finish(env)
    sections=deepcopy(output['paper_sections'])
    for section in sections:
        section['document']['content'].append(documents.text_document('章节独立复用试验。')['content'][0])
    return sections


def change(section,text):
    section['document']['content'].append(documents.text_document(text)['content'][0])
    section['text']=documents.plain(section['document'])


def test_new_task_and_only_abstract_edit_reuse_unchanged_chapters_with_original_charges(manuscript):
    sections=fresh_sections(manuscript)
    first,baseline,chunks,_=new_review(manuscript,sections,paper_hash='first-hash')
    assert len(chunks)==len(sections) and baseline['coverage_complete']
    _,same,new_chunks,calls=new_review(manuscript,sections,paper_hash='another-global-hash')
    assert not new_chunks and same['coverage_complete']
    assert len(calls)==1 and db.loads(calls[0]['manifest'])['stage']=='paper_cross_passages'
    assert all(row['reuse']['writing_task_id']==first['id'] for row in same['chunks'])
    assert all(row['reuse']['new_model_requests']==0 for row in same['chunks'])
    assert set(same['run_ids']) & {row['id'] for row in chunks}=={row['id'] for row in chunks}
    changed=deepcopy(sections);abstract=next(row for row in changed if row['kind']=='abstract')
    policy.save({'max_parallel_checks':2})
    change(abstract,'摘要只补充本章当前范围。')
    _,revised,new_chunks,calls=new_review(manuscript,changed,paper_hash='abstract-hash')
    assert len(new_chunks)==1 and db.loads(new_chunks[0]['manifest'])['section_id']==abstract['section_id']
    assert len(calls)==2 and revised['coverage_complete']
    assert sum('reuse' in row for row in revised['chunks'])==len(sections)-1
    assert db.one('SELECT COUNT(*) n FROM generation_runs WHERE task_id=?',(first['id'],))['n']==len(sections)+1


def test_other_chapter_evidence_does_not_invalidate_unchanged_chapter_review(manuscript):
    sections=fresh_sections(manuscript);pid=manuscript['pid'];target=sections[1]
    first=evidence.create(pid,{'kind':'author_statement','origin_type':'author','text':'作者说明本章的设计范围。'})
    target['manifest']={**target.get('manifest',{}),'evidence_versions':{first['id']:first['origin_version']}}
    _,baseline,initial,_=new_review(manuscript,sections)
    assert len(initial)==len(sections) and baseline['coverage_complete']
    changed=deepcopy(sections)
    second=evidence.create(pid,{'kind':'author_statement','origin_type':'author','text':'更新了作者说明中的设计边界。'})
    changed[1]['manifest']['evidence_versions']={second['id']:second['origin_version']}
    _,result,chunks,_=new_review(manuscript,changed)
    assert result['coverage_complete'] and len(chunks)==1
    assert db.loads(chunks[0]['manifest'])['section_id']==target['section_id']
    assert sum('reuse' in row for row in result['chunks'])==len(sections)-1
    untouched=next(row for row in db.rows("SELECT input_manifest_blob FROM writing_verification_runs WHERE stage='paper_chunk'")
        if unblob(row['input_manifest_blob'])['section_id']!=target['section_id'])
    assert first['id'] not in unblob(untouched['input_manifest_blob'])['evidence_versions']


def test_current_source_permission_is_rechecked_before_cache_reuse(manuscript,monkeypatch):
    sections=fresh_sections(manuscript);pid=manuscript['pid']
    source_file=file(manuscript['client'],pid,'仅供核对的完整研究原文。')
    source=db.one('SELECT * FROM sources WHERE file_id=?',(source_file['id'],))
    sections[0]['manifest']={**sections[0].get('manifest',{}),'source_ids':[source['id']]}
    _,result,chunks,_=new_review(manuscript,sections)
    assert result['coverage_complete'] and len(chunks)==len(sections)
    db.execute("UPDATE files SET egress='local_only' WHERE id=?",(source_file['id'],))
    monkeypatch.setattr(provider,'generate',lambda *a,**k:pytest.fail('revoked source was sent'))
    with pytest.raises(HTTPException,match='权限|外发'):new_review(manuscript,sections)


def test_rules_profile_and_frozen_guidance_changes_require_new_chapter_checks(manuscript):
    sections=fresh_sections(manuscript);pid=manuscript['pid']
    _,_,initial,_=new_review(manuscript,sections)
    assert len(initial)==len(sections)
    response=manuscript['client'].post(f'/api/v1/projects/{pid}/rules',json={
        'statement':'明确本章适用的研究限制。','modality':'mandatory','scope':'global'})
    assert response.status_code==200,response.text
    assert manuscript['client'].post(f'/api/v1/projects/{pid}/rule-packages').status_code==200
    _,_,rule_chunks,_=new_review(manuscript,sections)
    assert len(rule_chunks)==len(sections)
    db.set_setting('provider',{**provider.config(),'model':'paper-review-new-fixture'})
    _,_,profile_chunks,_=new_review(manuscript,sections)
    assert len(profile_chunks)==len(sections)
    profile_id=paper_writing.review_profile(pid,'primary')
    body={'profile_id':profile_id,'paper_hash':'guided-review','verification_scope_version':'different-frozen-scope'}
    task=tasks.enqueue(pid,'agent_paper_review',body)
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],))
    result=paper_pipeline.review(db.one('SELECT * FROM tasks WHERE id=?',(task['id'],)),body,sections)
    assert result['coverage_complete']
    assert len(db.rows("SELECT id FROM generation_runs WHERE task_id=? AND json_extract(manifest,'$.stage')='paper_chunk'",(task['id'],)))==len(sections)


def test_incomplete_review_is_rechecked_and_explicit_force_still_runs_new_checks(manuscript,monkeypatch):
    sections=fresh_sections(manuscript);original=provider.generate;first=[True]
    def transport(system,user,images=None):
        payload=inner(user)
        if payload.get('scope','').startswith('连续原文单元') and first[0]:
            first[0]=False
            return envelope({'coverage_complete':False,'findings':[],'summary':'本次无法完成本章核对。'})
        return original(system,user,images)
    monkeypatch.setattr(provider,'generate',transport)
    _,partial,initial,_=new_review(manuscript,sections)
    assert not partial['coverage_complete'] and len(initial)==len(sections)
    _,complete,chunks,_=new_review(manuscript,sections)
    assert complete['coverage_complete'] and len(chunks)==1
    assert sum('reuse' in row for row in complete['chunks'])==len(sections)-1
    _,forced,chunks,_=new_review(manuscript,sections,force=True)
    assert forced['coverage_complete'] and len(chunks)==len(sections)
    assert not any('reuse' in row for row in forced['chunks'])


def test_complete_coverage_followup_and_findings_are_reused_with_their_own_receipts(manuscript,monkeypatch):
    sections=fresh_sections(manuscript);original=provider.generate;first=[True]
    def transport(system,user,images=None):
        payload=inner(user)
        if payload.get('coverage_requirement'):
            return envelope({'receipts':[{'node_id':row['node_id'],'read':True,'reason':'核对本段原文和条件。'} for row in payload['passages']],
                'coverage_complete':True,'findings':[],'summary':'实际完成全部正文块补审。'})
        if payload.get('scope','').startswith('连续原文单元') and first[0]:
            first[0]=False
            return envelope({'findings':[{'kind':'coherence','severity':'warning','message':'保留原始核验发现。'}]})
        return original(system,user,images)
    monkeypatch.setattr(provider,'generate',transport)
    _,baseline,_,calls=new_review(manuscript,sections)
    assert baseline['coverage_complete'] and len(calls)==len(sections)+2
    record=next(row for row in baseline['chunks'] if row['coverage_receipt']['declaration']=='not_reported')
    _,result,chunks,calls=new_review(manuscript,sections)
    assert result['coverage_complete'] and not chunks and len(calls)==1
    reused=next(row for row in result['chunks'] if row['section_id']==record['section_id'])
    assert reused['coverage_receipt']==record['coverage_receipt'] and 'reuse' in reused
    assert any(row['message']=='保留原始核验发现。' for row in result['findings'])


def test_reuse_retains_all_findings_from_initial_review_and_coverage_followup(monkeypatch):
    from app.writing_agent import paper_review_reuse
    finding={'kind':'coherence','severity':'warning','message':'保留实际发现。','section_ids':['s']}
    record={'scope_id':'scope','section_id':'s','coverage_complete':True,'node_ids':['p'],
        'coverage_receipt':{'initial_run_id':'initial','declaration':'not_reported','followup':{
            'run_id':'followup','findings':[],'coverage_complete':True,'summary':'逐块完成实际补审。',
            'receipts':[{'node_id':'p','read':True,'reason':'已实际读完本块。'}]}}}
    monkeypatch.setattr(db,'one',lambda query,args:{'project_id':'pid','status':'completed','manifest':db.dumps({
        'stage':'paper_chunk' if args[0]=='initial' else 'paper_chunk_coverage','scope_id':'scope','section_id':'s'})})
    assert paper_review_reuse.complete('pid',record,{
        'findings':[deepcopy(finding) for _ in range(200)],'coverage_complete':True,'summary':'保留两份实际回应的全部问题。'})


def test_cancelled_executor_cannot_reuse_a_complete_chapter(live_task,monkeypatch):
    from app.writing_agent import paper_review_reuse
    db.execute('UPDATE tasks SET cancel_requested=1 WHERE id=?',(live_task['id'],))
    monkeypatch.setattr(tasks,'_validate_model_source_inputs',lambda *a,**k:pytest.fail('cancelled executor continued'))
    with pytest.raises(InterruptedError,match='失效或已取消'):
        paper_review_reuse.validate(live_task,{})
