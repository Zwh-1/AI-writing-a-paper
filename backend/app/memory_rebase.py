"""Explicit stage-boundary memory rebasing, retaining immutable paid evidence."""
from copy import deepcopy
from fastapi import HTTPException
from . import db,security,project_memory,memory_store


@db.atomic
def rebase(pid,task_id,*,apply=False,expected_watermark=None):
    task=db.one('SELECT * FROM tasks WHERE id=? AND project_id=?',(task_id,pid))
    if not task:raise HTTPException(404,'任务不存在或不属于项目')
    if task['status'] in ('queued','running'):raise HTTPException(409,'请在当前工作单元停止后更新记忆上下文')
    if db.one("SELECT id FROM generation_runs WHERE task_id=? AND status IN ('pending','sent','outcome_unknown') LIMIT 1",(task_id,)):
        raise HTTPException(409,{'code':'MEMORY_REBASE_REMOTE_UNRESOLVED','message':'此任务仍有远端结果未核实，保留原请求，不另发重复请求'})
    from .ai_runtime.policy import frozen
    protocol=deepcopy(frozen(task));old=protocol.get('memory') or {'entries':[]}
    fresh=project_memory.snapshot(pid)
    old_entries=project_memory.snapshot_entries(old);new_entries=project_memory.snapshot_entries(fresh)
    before={r['id']:r['revision'] for r in old_entries};after={r['id']:r['revision'] for r in new_entries}
    changed={identity for identity in before.keys()|after.keys() if before.get(identity)!=after.get(identity)}
    body=db.loads(task['payload'],{});output=db.loads(task.get('result'),{}) or {}
    sections=body.get('generation_order') or ([body['section_id']] if body.get('section_id') else [])
    if task['kind']=='agent_step':
        native=db.one('SELECT s.section_id,s.id FROM writing_steps st JOIN writing_sessions s ON s.id=st.session_id WHERE st.task_id=?',(task_id,))
        if native:
            sections=[native['section_id']]
            if db.one("SELECT g.id FROM generation_runs g JOIN writing_steps st ON st.task_id=g.task_id WHERE st.session_id=? AND g.status IN ('pending','sent','outcome_unknown') LIMIT 1",(native['id'],)):
                raise HTTPException(409,'此写作会话仍有远端结果未核实，不能重建上下文')
    learning_toggle=old.get('learning_policy',{}).get('enabled',True)!=fresh.get('learning_policy',{}).get('enabled',True)
    if learning_toggle:
        changed.update(ref['id'] for ref in [*old_entries,*new_entries] if ref.get('memory_kind')=='procedural_experience')
    metadata_changed=any(old.get(key)!=fresh.get(key) for key in ('learning_protocol','learning_policy','learning_topics','learning_model_assessments'))
    affected=[]
    for sid in sections:
        for ref in [*old_entries,*new_entries]:
            if ref['id'] not in changed:continue
            data=db.loads(security.read_blob(ref['blob']).decode())
            if memory_store.applicable(data,sid,task,body.get('conversation_id')):
                affected.append(sid);break
    affected=sorted(set(affected))
    plan={'task_id':task_id,'old_watermark':old.get('watermark',0),'new_watermark':fresh['watermark'],
          'changed_memory_ids':sorted(changed),'affected_section_ids':affected,
          'learning_metadata_changed':metadata_changed,
          'retained_section_ids':[r['section_id'] for r in output.get('paper_sections',[]) if r['section_id'] not in affected],
          'model_requests':0,'applied':False}
    if not apply:return plan
    if expected_watermark!=fresh['watermark']:raise HTTPException(409,'记忆水位已变化，请重新预览影响范围')
    if not changed and not metadata_changed and old.get('policy')==fresh['policy']:return {**plan,'applied':True,'unchanged':True}
    relevant=bool(affected) if sections else any(memory_store.applicable(db.loads(security.read_blob(ref['blob']).decode()),None,task,body.get('conversation_id')) for ref in [*old_entries,*new_entries] if ref['id'] in changed)
    if not relevant and not metadata_changed and old.get('policy')==fresh['policy']:return {**plan,'applied':True,'unchanged':True}
    archived=security.put_blob(db.dumps({'task':task,'plan':plan}).encode())
    protocol['memory']=fresh;body['ai_runtime']=protocol
    body['generation_intent_revision']=int(body.get('generation_intent_revision',0))+1
    body.setdefault('memory_rebases',[]).append({'archive_blob':archived,'watermark':fresh['watermark'],'affected_section_ids':affected})
    if task['kind']=='write_paper' and (affected or old.get('policy')!=fresh['policy']):
        output['paper_sections']=[r for r in output.get('paper_sections',[]) if r['section_id'] not in affected]
        output['completed_sections']=len(output['paper_sections']);output['complete']=False
        output['section_checks']=[r for r in output.get('section_checks',[]) if r.get('section_id') not in affected]
        for key in ('paper_hash','pending_chapter_candidate','project_understanding_checkpoint','preparation','delivery_evidence_plan','review','review_result','invalid_output'):
            output.pop(key,None)
    db.execute('UPDATE tasks SET payload=?,result=?,updated_at=? WHERE id=?',
               (db.dumps(body),db.dumps(output) if output else task.get('result'),db.now(),task_id))
    db.execute('UPDATE ai_task_protocols SET protocol=? WHERE task_id=?',(db.dumps(protocol),task_id))
    db.execute("UPDATE context_bundles SET state='invalidated' WHERE task_id=?",(task_id,))
    if task['kind']=='agent_step':
        step=db.one('SELECT * FROM writing_steps WHERE task_id=?',(task_id,))
        if step:
            session=db.one('SELECT * FROM writing_sessions WHERE id=?',(step['session_id'],))
            if db.one("SELECT id FROM tasks WHERE id IN (SELECT task_id FROM writing_steps WHERE session_id=?) AND status IN ('queued','running') LIMIT 1",(session['id'],)):
                raise HTTPException(409,'此写作会话仍有运行中的阶段，请先停止后更新')
            base=db.loads(session['base_versions_json'],{})
            from .writing_agent.impact import check_manifest
            check={**base};check.pop('project_memory',None)
            if check_manifest(pid,check):raise HTTPException(409,'来源、规则或基础正文也有变化，请核对后建立新的写作会话')
            base['project_memory']=project_memory.context(pid,fresh,'',session['section_id'],task=task)
            session_policy=db.loads(session['policy_json'],{})
            session_policy['memory_context_revision']=int(session_policy.get('memory_context_revision',0))+1
            base['memory_context_revision']=session_policy['memory_context_revision']
            db.execute('UPDATE writing_sessions SET base_versions_json=?,policy_json=? WHERE id=?',(db.dumps(base),db.dumps(session_policy),session['id']))
            db.execute("UPDATE context_bundles SET state='invalidated' WHERE task_id IN (SELECT task_id FROM writing_steps WHERE session_id=?)",(session['id'],))
            db.execute("UPDATE writing_steps SET state='superseded_context' WHERE session_id=?",(session['id'],))
            from .writing_agent import coordinator
            from .ai_runtime.policy import inherit_protocol
            iteration=db.one('SELECT COALESCE(MAX(iteration),0)+1 AS value FROM writing_steps WHERE session_id=?',(session['id'],))['value']
            with inherit_protocol(db.one('SELECT * FROM tasks WHERE id=?',(task_id,))):
                coordinator.enqueue(session['id'],'investigate',iteration)
            db.execute("UPDATE writing_sessions SET status='queued',updated_at=? WHERE id=?",(db.now(),session['id']))
    db.audit(pid,'memory_context_rebased',{**plan,'archive_blob':archived,'intent_revision':body['generation_intent_revision']})
    return {**plan,'applied':True,'archive_blob':archived,'next_action':'resume_existing_task' if task['kind']!='agent_step' else 'native_stage_queued'}
