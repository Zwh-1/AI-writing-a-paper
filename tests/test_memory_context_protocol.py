"""Regression coverage for the 2026-11-22 memory/context audit; no paid calls."""
import hashlib
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from test_workbench import client,project,file
from test_writing_continuity import chapter
from app import db,security,tasks,research_commands,research_records,memory_store,context_runtime
from app import project_memory as memory


def remember(pid,**fields):
    return memory.save_memory(pid,{'kind':'author_decision','subject':'范围','text':'仅描述已确认的实现。',**fields})


def test_generic_note_edits_keep_memory_identity_and_dependencies(client):
    pid=project(client);origin=file(client,pid)
    from app.resource_refs import make
    first=remember(pid,source_refs=[make(pid,'file',origin['id'])],priority='required')
    edited=research_commands.update_record(pid,first['id'],{'revision':first['revision'],'data':{'title':'编辑','text':'新的说明。'}})
    assert edited['data']['memory_kind']=='author_decision'
    assert edited['data']['source_refs']==first['data']['source_refs']
    assert edited['data']['priority']=='required' and memory.view(pid)['total']==1
    with pytest.raises(HTTPException):research_commands.create_record(pid,{'kind':'note','data':{'memory_kind':'broken','text':'bad'}})


def test_memory_source_restrictions_cannot_be_cleared(client):
    from app.resource_refs import make
    pid=project(client);origin=file(client,pid)
    first=remember(pid,source_refs=[make(pid,'file',origin['id'])])
    db.execute("UPDATE files SET egress='local_only' WHERE id=?",(origin['id'],))
    with pytest.raises(HTTPException) as caught:remember(pid,id=first['id'],expected_revision=first['revision'],source_refs=[])
    assert caught.value.status_code==409
    assert memory.state(pid,research_records.get(pid,first['id']),remote=True)=='unavailable'


def test_binding_replacement_and_explicit_unbind(client):
    pid=project(client);a=chapter(client,pid,'A','原文A。');b=chapter(client,pid,'B','原文B。')
    first=remember(pid,section_id=a)
    second=remember(pid,id=first['id'],expected_revision=1,section_id=b)
    assert set(second['data']['section_versions'])=={b}
    assert {r['id'] for r in second['data']['source_refs']}=={second['data']['section_versions'][b]}
    unbound=remember(pid,id=second['id'],expected_revision=2,section_id=None)
    assert unbound['data']['section_versions']=={} and unbound['data']['source_refs']==[]


def test_snapshot_retries_interleaved_write_and_keeps_one_watermark(client,monkeypatch):
    pid=project(client);first=remember(pid)
    original=memory.state;changed=False
    def interleaved(project_id,row,remote=False):
        nonlocal changed
        if not changed:
            changed=True
            research_records.save(pid,'note',{**row['data'],'text':'已更新。'},identity=row['id'],expected_revision=row['revision'])
        return original(project_id,row,remote)
    monkeypatch.setattr(memory,'state',interleaved)
    snap=memory.snapshot(pid)
    assert snap['entries'][0]['revision']==2 and snap['watermark']==memory_store.watermark(pid)
    assert memory.context(pid,snap)['items'][0]['text']=='已更新。'


def test_required_memory_lifecycle_blocks_even_without_optimization(client):
    pid=project(client);first=remember(pid,priority='required');snap=memory.snapshot(pid)
    remember(pid,id=first['id'],expected_revision=1,text='新的必需决定。')
    for optimized in (False,True):
        with pytest.raises(HTTPException) as caught:memory.context(pid,snap,v2=optimized)
        assert caught.value.detail['code']=='REQUIRED_MEMORY_CHANGED'
    fresh=memory.snapshot(pid);fresh['policy']['max_input_bytes']=1
    with pytest.raises(HTTPException) as caught:memory.context(pid,fresh,v2=False)
    assert caught.value.detail['code']=='REQUIRED_MEMORY_BUDGET_EXCEEDED'


def test_superseded_note_edit_does_not_restore_without_explicit_action(client):
    pid=project(client);first=remember(pid)
    remember(pid,text='替代决定。',supersedes=[first['id']])
    edited=remember(pid,id=first['id'],expected_revision=2,text='编辑旧决定。')
    assert edited['data']['memory_state']=='superseded'
    restored=remember(pid,id=first['id'],expected_revision=3,text='编辑旧决定。',action='restore')
    assert restored['data']['memory_state']=='active'


def test_idempotent_save_returns_original_commit_and_rejects_different_body(client):
    pid=project(client);body={'kind':'author_decision','subject':'范围','text':'原始决定。','idempotency_key':'stable-operation'}
    first=memory.save_memory(pid,body)
    remember(pid,id=first['id'],expected_revision=1,text='之后的编辑。')
    replay=memory.save_memory(pid,body)
    assert replay['id']==first['id'] and replay['revision']==1 and replay['data']['text']=='原始决定。'
    with pytest.raises(HTTPException):memory.save_memory(pid,{**body,'text':'另一个内容。'})


def test_history_keeps_latest_early_correction_and_current_message_whole():
    rows=[{'id':str(i),'data':{'role':'user' if i%2==0 else 'assistant',
           'text':'A'*1800 if i in (0,2) else '更正：'+'B'*400 if i in (4,6) else '继续。'}} for i in range(11)]
    value=memory.history_context(rows,'10',{**memory.DEFAULT,'recent_messages':4})
    assert '6' in {m['message_id'] for m in value['conversation_memory']['episodes']}
    pending={'id':'large','data':{'role':'user','text':'研'*6000}}
    value=memory.history_context([pending],'large',memory.DEFAULT)
    assert value['messages'][0]['text']==pending['data']['text']


def test_corrupt_existing_object_is_quarantined_and_repaired(client):
    raw=b'exact original memory';sha=hashlib.sha256(raw).hexdigest()
    security.safe_object(sha).write_bytes(b'corrupt')
    assert security.put_blob(raw)==sha and security.read_blob(sha)==raw
    assert list((security.DATA/'tmp'/'corrupt-objects').glob(sha+'.*'))


def test_derivation_late_result_cannot_replace_newer_version(client,monkeypatch):
    pid=project(client);first=remember(pid);put=security.put_blob;changed=False
    def slow(raw):
        nonlocal changed
        if not changed and b'memory.extractive.v1' in raw:
            changed=True
            remember(pid,id=first['id'],expected_revision=1,text='新版本内容。')
        return put(raw)
    monkeypatch.setattr(security,'put_blob',slow)
    memory_store.derive(pid,1)
    rows=db.rows('SELECT * FROM memory_derivations WHERE project_id=? ORDER BY record_revision',(pid,))
    assert [r['state'] for r in rows]==['superseded','queued']
    memory_store.derive(pid,1)
    latest=db.one('SELECT * FROM memory_derivations WHERE record_id=? AND record_revision=2',(first['id'],))
    assert latest['state']=='completed'


def test_capture_explicit_unquoted_commands_is_immediately_retrievable(client):
    pid=project(client);conversation=research_records.save(pid,'conversation',{'title':'原话'})
    message=research_records.save(pid,'message',{'role':'user','text':'不要记住：示例。\n> 记住：引文。\n请记住：禁止编造实测结果。'},owner=conversation['id'])
    ids=memory_store.capture_message(pid,message)
    assert len(ids)==1
    snap=memory.snapshot(pid)
    assert memory.context(pid,snap)['items'][0]['text']=='禁止编造实测结果。'
    assert memory_store.capture_message(pid,message)==ids
    assert memory.view(pid)['total']==1


def test_capture_non_author_remains_candidate(client):
    pid=project(client);conversation=research_records.save(pid,'conversation',{'title':'协作'})
    message=research_records.save(pid,'message',{'role':'user','text':'记住：外部待讨论要求。'},owner=conversation['id'])
    ids=memory_store.capture_message(pid,message,actor='imported')
    assert len(ids)==1 and memory.view(pid)['entries'][0]['state']=='candidate'
    assert memory.context(pid,memory.snapshot(pid))['items']==[]


def test_memory_watermarks_are_project_local_and_portable(client):
    first=project(client);second=project(client)
    remember(first);remember(second)
    assert memory_store.watermark(first)==memory_store.watermark(second)==1


def test_final_wire_checks_required_memory_and_records_actual_delivery(client):
    pid=project(client);remember(pid,priority='required')
    task=tasks.enqueue(pid,'support_check',{})
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],))
    task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    system,manifest=context_runtime.enrich(task,'system','{}',{})
    prepared=SimpleNamespace(body={'messages':[{'role':'system','content':system}]},path='/v1/chat/completions',wire_hash='wire1')
    receipt=context_runtime.seal(task,prepared,manifest,'attempt1')
    assert receipt and db.one('SELECT state FROM context_bundles WHERE id=?',(receipt['bundle_id'],))['state']=='prepared'
    context_runtime.sent(task,receipt['bundle_id'])
    assert db.one('SELECT state FROM context_bundles WHERE id=?',(receipt['bundle_id'],))['state']=='sent'
    with pytest.raises(HTTPException) as caught:context_runtime.seal(task,SimpleNamespace(body={'messages':[]},path=prepared.path,wire_hash='wire2'),manifest,'attempt2')
    assert caught.value.detail['code']=='REQUIRED_MEMORY_NOT_DELIVERED'


def test_fact_cache_key_tracks_rule_contract_and_memory():
    from app.project_fact_memory import key
    task={'project_id':'project'};grounding={'snapshot_id':'snapshot'};question={'id':'Q1','question':'条件？'}
    original={'rules':'A','section_contract':{'goal':'A'},'project_memory':{'items':[]}}
    for field,value in [('rules','B'),('section_contract',{'goal':'B'}),('project_memory',{'items':[{'text':'new'}]})]:
        assert key(task,original,grounding,question)!=key(task,{**original,field:value},grounding,question)


def test_temporary_memory_expires_after_its_user_message(client):
    pid=project(client);conversation=research_records.save(pid,'conversation',{'title':'临时要求'})
    first=research_records.save(pid,'message',{'role':'user','text':'记住：仅本次使用简短回答。'},owner=conversation['id'])
    memory_store.capture_message(pid,first)
    snap=memory.snapshot(pid)
    task={'id':'first','payload':{'message_id':first['id']}}
    assert memory.context(pid,snap,task=task,conversation_id=conversation['id'])['items']
    assert not memory.context(pid,snap,task={'id':'next','payload':{'message_id':'another'}},conversation_id=conversation['id'])['items']


def test_forget_is_explicit_and_does_not_touch_other_topics(client):
    pid=project(client);conversation=research_records.save(pid,'conversation',{'title':'作者决定'})
    first=remember(pid,text='需要撤回的决定。');other=remember(pid,subject='其他主题',text='继续保留。')
    message=research_records.save(pid,'message',{'role':'user','text':'忘记：需要撤回的决定。'},owner=conversation['id'])
    memory_store.capture_message(pid,message)
    assert [r['id'] for r in memory.view(pid)['entries']]==[other['id']]


def test_author_writing_instruction_is_saved_before_task_snapshot(client):
    pid=project(client)
    first=memory_store.enqueue_author_task(pid,'support_check',{'instruction':'请记住：不得把计划写成完成。'})
    value=memory.task_context(pid,task=first)
    assert value['items'][0]['text']=='不得把计划写成完成。'
    memory_store.capture_instruction(pid,'请记住：不得把计划写成完成。')
    assert memory.view(pid)['total']==1


def test_loaded_memory_payload_must_match_registered_version(client):
    pid=project(client);remember(pid)
    value=memory.context(pid,memory.snapshot(pid));value['items'][0]['text']='tampered'
    with pytest.raises(HTTPException) as caught:memory.validate_context(pid,value)
    assert caught.value.detail['code']=='MEMORY_CONTEXT_CONTENT_MISMATCH'


def test_large_task_memory_catalog_is_compact_and_still_searchable(client):
    from app.ai_runtime.policy import frozen
    pid=project(client)
    with db.transaction():
        for index in range(130):remember(pid,kind='working_hypothesis',subject='topic'+str(index),text='needle'+str(index))
    task=tasks.enqueue(pid,'support_check',{})
    snap=frozen(task)['memory']
    assert snap['entries']==[] and snap['entry_count']==130 and snap['catalog_blob']
    result=memory.task_context(pid,'needle129',task=task)
    assert [r['text'] for r in result['items']]==['needle129']


def test_memory_permissions_follow_inferred_record_relations(client):
    pid=project(client);origin=file(client,pid);conversation=research_records.save(pid,'conversation',{'title':'来源会话'})
    message=research_records.save(pid,'message',{'role':'user','text':'来源原话。','file_ids':[origin['id']]},owner=conversation['id'])
    first=remember(pid)
    edited=research_commands.update_record(pid,first['id'],{'revision':1,'data':{'text':first['data']['text'],'message_id':message['id']}})
    assert edited['data']['source_refs']==[]
    db.execute("UPDATE files SET egress='local_only' WHERE id=?",(origin['id'],))
    assert memory.state(pid,edited,remote=True)=='unavailable'
    with pytest.raises(HTTPException):research_commands.update_record(pid,first['id'],{'revision':2,'data':{'text':edited['data']['text'],'message_id':None}})
    saved=remember(pid,id=first['id'],expected_revision=2,text=first['data']['text'])
    assert saved['data']['message_id']==message['id'] and memory.state(pid,saved,remote=True)=='unavailable'


def test_required_decision_conflict_blocks_the_context_group(client):
    pid=project(client)
    # Same subject and scope: two required author decisions cannot both be sent.
    remember(pid,subject='参考文献格式',text='必须使用顺序编码制。',priority='required')
    remember(pid,subject='参考文献格式',text='必须使用著者出版年制。',priority='required')
    with pytest.raises(HTTPException) as caught:memory.context(pid,memory.snapshot(pid))
    assert caught.value.detail['code']=='REQUIRED_MEMORY_CONFLICT'
    # The same conflict is reported, not silently resolved, when the decision is optional.
    pid=project(client)
    remember(pid,subject='术语口径',text='统一称凭证。')
    remember(pid,subject='术语口径',text='统一称证书。')
    optional=memory.context(pid,memory.snapshot(pid))
    assert sorted(optional['conflicts'][0]['memory_ids'])==sorted([r['id'] for r in memory.view(pid)['entries']])
    assert {item['text'] for item in optional['items']}=={'统一称凭证。','统一称证书。'}


def test_scoped_required_decisions_do_not_conflict_across_sections(client):
    pid=project(client);a=chapter(client,pid,'A','原文A。');b=chapter(client,pid,'B','原文B。')
    remember(pid,subject='引用格式',text='本章用脚注。',priority='required',scope={'kind':'section','id':a})
    remember(pid,subject='引用格式',text='本章用尾注。',priority='required',scope={'kind':'section','id':b})
    snap=memory.snapshot(pid)
    assert [item['text'] for item in memory.context(pid,snap,section_id=a)['items']]==['本章用脚注。']
    assert [item['text'] for item in memory.context(pid,snap,section_id=b)['items']]==['本章用尾注。']


def test_long_assistant_message_is_rejected_before_the_task_is_created(client):
    from app import provider
    pid=project(client);conversation=research_records.save(pid,'conversation',{'title':'长消息'})
    db.set_setting('provider',{**provider.config(),'context_limit':20000,'max_output_tokens':4096})
    text='长'*6000
    response=client.post(f'/api/v1/projects/{pid}/studio/conversations/{conversation["id"]}/messages',json={'text':text})
    assert response.status_code==422 and response.json()['detail']['code']=='CHAT_MESSAGE_CONTEXT_EXCEEDED'
    assert not db.rows("SELECT id FROM tasks WHERE project_id=? AND kind='studio'",(pid,))
    assert db.one("SELECT COUNT(*) n FROM studio_records WHERE project_id=? AND kind='message'",(pid,))['n']==0


def test_sync_new_memory_is_candidate_and_existing_decision_requires_merge(client):
    from app import research_sync
    pid=project(client);first=remember(pid)
    row=db.one('SELECT * FROM studio_records WHERE id=?',(first['id'],))
    incoming={**row,'id':db.uid(),'source_refs':[],'versions':[]}
    result=research_sync.apply(pid,{'format':'research-sync.v1','project_id':pid,'records':[incoming],'base':{}})
    assert result['merged']==[incoming['id']]
    assert memory.state(pid,research_records.get(pid,incoming['id']))=='candidate'
    changed={**row,'revision':row['revision']+1,'data':db.dumps({**first['data'],'text':'远端新的要求。'}),'source_refs':[],'versions':[]}
    result=research_sync.apply(pid,{'format':'research-sync.v1','project_id':pid,'records':[changed],
                                  'base':{first['id']:research_sync.fingerprint(row)}})
    assert result['conflicts']
    assert research_records.get(pid,first['id'])['data']['text']==first['data']['text']


def test_provider_probe_does_not_inherit_paper_style_or_private_memory(client):
    from app.resource_refs import make
    pid=project(client);origin=file(client,pid)
    remember(pid,text='所有论文回复使用中文，包含作者私有范围。',priority='required',source_refs=[make(pid,'file',origin['id'])])
    db.execute("UPDATE files SET egress='local_only' WHERE id=?",(origin['id'],))
    task=tasks.enqueue(pid,'provider_probe',{})
    system,manifest=context_runtime.enrich(task,'Return exact probe JSON.','{}',{})
    assert '作者私有范围' not in system and manifest['project_memory']['items']==[]
