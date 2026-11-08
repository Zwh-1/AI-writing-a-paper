"""Model responses are synthetic; tool calls use the real SDK and subprocess."""
import pytest
from fastapi import HTTPException
from test_workbench import client, project, file
from test_writing_tool_runtime import env, pure_literature, running_task, envelope
from test_integration import install
from app import db, tasks, writing_tool_runtime as runtime
from app.mcp_integration import bridge, catalog, registry


def live_task(pid):
    task = tasks.enqueue(pid, 'chat', {})
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?", (task['id'],))
    return db.one('SELECT * FROM tasks WHERE id=?', (task['id'],))


def test_assistant_checkpoint_resumes_pending_action_without_repeating_model_or_tool(client, monkeypatch):
    pid = project(client); installed = install(client, pid); task = live_task(pid)
    tool = next(t for t in catalog.tools_for_task(task, 'chat') if t['entry']['name'] == 'project_overview')
    models = []
    def model(*args, **kwargs):
        models.append(args[2])
        return ({'action': 'tool', 'name': tool['alias'], 'arguments': {}} if len(models) == 1 else {'text': '合成回答', 'citations': []}), {'id': 'synthetic-run'}
    original = bridge.execute
    class ProcessExit(BaseException): pass
    def interrupted(*args, **kwargs):
        original(*args, **kwargs)
        raise ProcessExit()
    extra = {'assistant_agent_snapshot': {'capabilities': ['knowledge']}}
    monkeypatch.setattr(bridge, 'execute', interrupted)
    with pytest.raises(ProcessExit): bridge.chat(task, {}, '合成系统', [], [], [], extra, model)
    assert len(models) == 1
    monkeypatch.setattr(bridge, 'execute', original)
    answer, _ = bridge.chat(task, {}, '合成系统', [], [], [], extra, model)
    assert answer['text'] == '合成回答' and len(answer['_mcp_call_ids']) == 1
    assert bridge.chat(task, {}, '合成系统', [], [], [], extra, model)[0] == answer
    assert len(models) == 2 and db.one('SELECT COUNT(*) n FROM mcp_call_attempts')['n'] == 1
    service = registry.server(pid, installed['server_id'])
    registry.set_state(pid, service['id'], service['revision'], 'disabled')
    # A revoked tool also changes the allowed catalog and invalidates the cache.
    with pytest.raises(HTTPException): bridge.chat(task, {}, '合成系统', [], [], [], extra, model)


def test_assistant_capability_scope_excludes_knowledge_tools(client):
    pid = project(client); install(client, pid); task = live_task(pid)
    observed = []
    def model(*args, **kwargs):
        observed.append(args[2]); return {'text': '仅翻译'}, {}
    bridge.chat(task, {'text': 'translate'}, '合成系统', [], [], [], {'assistant_agent_snapshot': {'capabilities': ['document']}}, model)
    assert 'available_tools' not in observed[0]
    assert not db.rows('SELECT * FROM mcp_calls')


@pytest.mark.parametrize('native', [False, True])
def test_writing_real_mcp_passage_is_evidence_and_cached_results_recheck_access(env, monkeypatch, native):
    from app.writing_agent import provider_adapter, profiles
    from app.writing_agent.evidence import get
    pid = env['pid']; install(env['client'], pid); pure_literature(env)
    original = file(env['client'], pid, '合成文献：授权必须同时满足来源许可与当前项目范围。')
    source = db.one('SELECT id FROM sources WHERE file_id=?', (original['id'],))
    profile = profiles.current_default(pid)
    if native:
        # Publish a new profile via the existing service, preserving profile immutability.
        profile = profiles.create(pid, {'role': 'draft', 'configuration': {**profile['configuration'], 'tool_mode': 'native'}})
    task = running_task(env)
    tool = next(t for t in catalog.tools_for_task(task, 'collect_materials') if t['entry']['name'] == 'read_source')
    seen = []
    def model(*args, **kwargs):
        seen.append(args)
        if len(seen) > 1: return envelope({'action': 'done', 'summary': '已读一段合成原文'}) if not native else {'text': '已读一段合成原文', 'tool_calls': [], 'message': None, 'items': []}
        action = {'action': 'tool', 'name': tool['alias'], 'arguments': {'source_id': source['id']}}
        if not native: return envelope(action)
        return {'text': '', 'tool_calls': [{'id': 'source-1', 'name': action['name'], 'arguments': action['arguments']}], 'message': None, 'items': []}
    monkeypatch.setattr(provider_adapter, 'call', model)
    section = db.one('SELECT * FROM sections WHERE id=?', (env['sid'],))
    result = runtime.collect(task, section, '核对授权条件', profile_id=profile['id'])
    assert result['evidence_ids'] and len(result['tool_observations']) == 1
    item = get(pid, result['evidence_ids'][0], remote=True)
    assert item['origin_type'] == 'source'
    assert runtime.collect(task, section, '核对授权条件', profile_id=profile['id']) == result
    assert len(seen) == 2 and db.one('SELECT COUNT(*) n FROM mcp_call_attempts')['n'] == 1
    db.execute("UPDATE files SET egress='local_only' WHERE id=?", (original['id'],))
    with pytest.raises(HTTPException): runtime.collect(task, section, '核对授权条件', profile_id=profile['id'])
    assert len(seen) == 2
