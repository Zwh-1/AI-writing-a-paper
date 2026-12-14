"""Bounded material investigation shared by chapter writers and the writing agent.

Every remote call uses the existing task ledger. Checkpoints live in ordinary
writing steps so a replay reuses known responses and never resends an unknown
request. This module collects material; it never creates or adopts prose.
"""
import json
import math
import re
from copy import deepcopy

from fastapi import HTTPException
from . import db, provider, security
from .source_payload import token_upper_bound
from .writing_agent.common import blob, unblob, digest, fail, state
from .writing_agent import evidence, profiles, prompts, tools, provider_adapter

VERSION = 'writing_material_runtime.v1'


def channel_feedback(checkpoint, call, error):
    """One explicit local parameter correction, without changing search scope."""
    detail = error.detail if isinstance(error, HTTPException) else None
    if (not isinstance(error, HTTPException) or error.status_code != 422
            or call.get('name') != 'search_writing_materials' or not isinstance(detail, dict)
            or detail.get('code') != 'INVALID_TOOL_ARGUMENTS' or detail.get('field') != 'channels_json'):
        raise error
    if checkpoint.get('channel_feedback_used'):
        raise HTTPException(409, {'code':'TOOL_REPAIR_LIMIT','message':'检索通道经一次明确纠正后仍无效，已保留检查点'}) from error
    checkpoint['channel_feedback_used'] = True
    return {'outcome':'recoverable_error','error':deepcopy(detail),
            'policy':'原调用未执行检索；按allowed_channels修正参数，不能扩大权限或把错误当作证据。'}


def _model_observation(name, result):
    """Keep each read text once; storage retains the complete sealed bundle."""
    if name != 'read_writing_materials':
        return result
    bundle = result['data']
    from .writing_retrieval import for_model
    view = for_model(bundle)
    for group in ('constraints', 'primary_evidence', 'guidance', 'derived_context'):
        view[group] = [{key: value for key, value in item.items()
                        if key in ('id', 'title', 'text', 'source_ref', 'locator', 'kind', 'conditions',
                                   'reference_ids', 'read_scope', 'semantic_support', 'channel')}
                       for item in bundle.get(group, [])]
    return {**result, 'data': view}


_DSML_INVOKE = re.compile(r'<｜｜DSML｜｜\s*invoke\s+name="([^"]+)"')
_DSML_ARGUMENTS = re.compile(r'<｜｜DSML｜｜\s*parameter\s+name="arguments"\s*:\s*')


def _dsml_actions(text):
    """Decode native tool markup returned under a JSON-action contract.

    Some routed models emit DeepSeek's DSML call markup even when the session
    asks for JSON tool actions.  A generic JSON extractor then reads the inner
    argument object as the whole action and loses the ``action`` field.  Decode
    the markup explicitly so the already paid response stays replayable.
    """
    if not isinstance(text, str) or '<｜｜DSML｜｜' not in text:
        return None
    invokes = list(_DSML_INVOKE.finditer(text))
    if not invokes:
        return None
    actions = []
    for index, match in enumerate(invokes):
        end = invokes[index + 1].start() if index + 1 < len(invokes) else len(text)
        marker = _DSML_ARGUMENTS.search(text[match.end():end])
        if not marker:
            return None
        start = match.end() + marker.end()
        try:
            arguments, _ = json.JSONDecoder().raw_decode(text[start:].lstrip())
        except (ValueError, TypeError):
            return None
        if not isinstance(arguments, dict):
            return None
        actions.append({'action': 'tool', 'name': match.group(1), 'arguments': arguments})
    return actions or None


def current_evidence(pid, identities):
    """A reading can gain passages; downstream stages use its final version."""
    from .document_reading import context as reading_context
    result = []
    readings = set()
    for identity in dict.fromkeys(identities):
        item = evidence.get(pid, identity, remote=True)
        if item['origin_type'] == 'document_reading':
            if item['origin_id'] in readings:
                continue
            reading = reading_context(pid, item['origin_id'], remote=True)
            readings.add(item['origin_id'])
            if reading['intent'] != 'research':
                continue
            item = evidence.sync_reading(pid, item['origin_id'])
        if item['kind'] != 'guidance_observation':
            result.append(item['id'])
    return result


def _save(step_id, checkpoint, assert_active, epoch):
    with db.transaction():
        assert_active()
        db.execute('UPDATE writing_steps SET output_blob=? WHERE id=? AND state=? AND lease_epoch=?',
                   (blob({'runtime_checkpoint': checkpoint}), step_id, 'running', epoch))


def run_investigation(task, step, session, profile, payload, manifest, *,
                      system=None, max_rounds=None, max_tool_calls=None,
                      allowed_tools=None, assert_active=None):
    """Execute native or JSON tool actions, persisting each completed action.

    The caller owns step/session lifecycle. Its step must point at the running
    parent task, preserving cancellation, request accounting and lease guards.
    """
    from .deepagent_runtime.policy import enabled as deep_enabled
    if deep_enabled(task,context=payload,manifest=manifest):
        from .deepagent_runtime.adapters import investigate
        return investigate(task,step,session,profile,payload,manifest,allowed_tools=allowed_tools)
    from .writing_agent.coordinator import assert_lease
    config = profile['configuration']
    from .quality_experiments import scoped_refs
    if scoped_refs(session['project_id']) is not None:
        scoped_tools={'search_writing_materials','read_writing_materials'}
        allowed_tools=scoped_tools if allowed_tools is None else set(allowed_tools)&scoped_tools
    rounds = max_rounds if max_rounds is not None else config.get('max_turns', 6)
    maximum = max_tool_calls if max_tool_calls is not None else config.get('max_tool_calls', 24)
    if type(rounds) is not int or not 1 <= rounds <= 6 or type(maximum) is not int or not 1 <= maximum <= 24:
        fail('INVALID_POLICY', '取材轮数或工具次数超出范围')
    native = config.get('tool_mode', 'json') == 'native'
    from .optimization import for_task
    from . import assistant_actions as actions
    optimized=bool(for_task(task))
    catalog = tools.investigation_catalog(native=native,include_knowledge=bool(manifest.get('knowledge_refs')),
                            include_code=bool(session.get('target_snapshot_id')),allowed_tools=allowed_tools)
    from .mcp_integration.catalog import tools_for_task
    mcp_tools=tools_for_task(task,'collect_materials')
    mcp_tools=[tool for tool in mcp_tools if 'tool:'+tool['entry']['name'] not in tool['binding']['policy'].get('write_operations',[]) and not tool['entry'].get('host_write',False)]
    if allowed_tools is not None:mcp_tools=[tool for tool in mcp_tools if tool['alias'] in allowed_tools]
    catalog.extend(tool['schema'] if native else {'name':tool['alias'],'description':tool['schema']['function']['description'],
                   'parameters':tool['entry']['input_schema']} for tool in mcp_tools)
    permitted = {tool['function']['name'] if native else tool['name'] for tool in catalog}
    from .ai_runtime.policy import frozen
    skills=frozen(task).get('skills')
    if skills and skills['policy']['enabled']:
        payload={**payload,'skill_catalogue':[{'id':s['id'],'description':s['description'],'version':s['version']} for s in skills['catalogue']]}
    else:
        catalog=[tool for tool in catalog if (tool['function']['name'] if native else tool['name'])!='load_skill']
        permitted.discard('load_skill')
    full_catalog=deepcopy(catalog);selection=None
    if optimized:
        from .tool_selection import select,name
        discovery={'name':'discover_tools','description':'从本次冻结目录按问题发现工具，不扩大权限','parameters':{'type':'object','properties':{'query':{'type':'string'}},'required':['query'],'additionalProperties':False}}
        catalog.append({'type':'function','function':discovery} if native else discovery)
        full_catalog=deepcopy(catalog)
        base={'search_writing_materials','read_writing_materials','open_literature_document','read_document_outline','read_document_range'}
        base.add('discover_tools')
        required=base&{name(t) for t in catalog}
        from .optimization import enabled
        if enabled('tools',task):catalog,selection=select(task,'collect_materials',full_catalog,db.dumps(payload.get('query',payload.get('instruction',''))),required)
        else:catalog=deepcopy(full_catalog);selection={'strategy':'legacy','catalog_hash':digest(full_catalog)}
        permitted={name(t) for t in catalog}
    system = tools.investigation_system(system or prompts.INVESTIGATE,session.get('target_snapshot_id'))
    if optimized:system+='\n新动作契约：JSON完成动作为 {"action":"final","reply":{"text":"取材总结","citations":[],"gaps":[]}}；调用动作为 {"action":"tool","name":"允许工具名","arguments":{...}}。'
    assert_active = assert_active or (lambda: assert_lease(step['id'], manifest['lease_epoch']))
    epoch=manifest.get('lease_epoch',step.get('lease_epoch',0))
    original = unblob(step['output_blob']) if step.get('output_blob') else {}
    checkpoint = original.get('runtime_checkpoint')
    fingerprint = digest([VERSION, profile['route_fingerprint'], payload, system,
                          full_catalog if optimized else sorted(permitted), rounds, maximum])
    if checkpoint and checkpoint.get('fingerprint') != fingerprint:
        fail('INPUT_VERSION_CHANGED', '取材检查点的上下文或配置已变化', 409)
    # Preserve the checkpoint identity used by earlier task versions; the
    # actual transport prompt still enters every capacity check below.
    system,manifest=provider_adapter.prepare_system(task,system,payload,manifest)
    if not checkpoint:
        from .writing_agent.packing import for_transport
        model_payload=for_transport(payload,system)
        checkpoint = {'fingerprint': fingerprint, 'turn': 0, 'count': 0,
                      'messages': [{'role': 'user', 'content': db.dumps({'context': model_payload} if native else {'context': model_payload, 'available_tools': catalog})}],
                      'items': None, 'evidence_ids': [e['id'] for e in payload.get('evidence', [])
                                                   if e['id'] in manifest.get('source_evidence', {})],
                      'pending': None, 'observations': []}
    if optimized:
        actions.initialize(checkpoint)
        checkpoint.setdefault('catalog_selection',selection)
        checkpoint.setdefault('selected_catalog',catalog)
        catalog=checkpoint['selected_catalog']
        permitted={name(t) for t in catalog}

    def finish(summary, limited=False, reason=None):
        result = {'summary': str(summary)[:6000],
                  'evidence_ids': current_evidence(session['project_id'], checkpoint['evidence_ids']),
                  'limit_reached': limited, 'tool_observation_ids': checkpoint['observations']}
        read_rows=db.rows("SELECT result_blob FROM tool_observations WHERE step_id=? AND tool_name='read_writing_materials' ORDER BY rowid",(step['id'],))
        if read_rows:result['material_bundles']=[value['data'] for row in read_rows if isinstance((value:=unblob(row['result_blob'])).get('data'),dict)]
        if reason:
            result['unresolved'] = [reason]
        return result

    while checkpoint['pending'] or (len(checkpoint.get('counted_run_ids',[])) if optimized else checkpoint['turn']) < rounds:
        assert_active()
        messages, items = checkpoint['messages'], checkpoint['items']
        if not checkpoint['pending']:
            from .mcp_integration.bridge import validate_observations
            validate_observations(task, step['id'])
            _, cfg, _ = profiles.for_session(session['project_id'], profile['id'])
            frame = {'messages': messages, 'tools': catalog if native else []}
            if items is not None:
                frame['items'] = items
            from .token_measurement import input_estimate
            if input_estimate(system, db.dumps(frame),{**cfg,'agent_transport':native}) + int(cfg.get('max_output_tokens', 8192)) > int(cfg.get('context_limit', 32000)):
                return finish('调查输入达到上限，保留实际读取的依据；未读取目录不作为证据。', True, 'context_limit')
            _save(step['id'], checkpoint, assert_active,epoch)
            with actions.response_scope(checkpoint,lambda:_save(step['id'],checkpoint,assert_active,epoch),rounds) if optimized else __import__('contextlib').nullcontext():
                response = provider_adapter.call(task, profile, system, payload,
                    {**manifest, 'investigation_round': checkpoint['turn']},
                    catalog if native else None, messages, items)
            if optimized:
                actions.response(checkpoint,response.get('run_id') or digest(response),rounds)
                _save(step['id'], checkpoint, assert_active,epoch)
            calls = response.get('tool_calls', [])
            if native and calls:
                identities=[c.get('id') for c in calls]
                if any(not isinstance(i,str) or not i for i in identities) or len(set(identities))!=len(identities):
                    fail('INVALID_TOOL_CALL','原生批次调用ID必须非空且唯一')
            if native and calls:
                if response.get('message'):
                    messages.append(response['message'])
                if response.get('items'):
                    checkpoint['items'] = (items if items is not None else messages[:1]) + response['items']
            elif not native:
                dsml = _dsml_actions(response['text']) or []
                try:
                    action = dsml[0] if dsml else provider.parse_json(response['text'])
                    if optimized:
                        from .ai_contracts.responses import action as validate_action
                        action=validate_action(action)
                except (provider.ProviderError,__import__('pydantic').ValidationError):
                    if not optimized:raise
                    messages.extend([{'role':'assistant','content':response['text']},{'role':'user','content':db.dumps(actions.structure_feedback(checkpoint))}])
                    checkpoint['turn']+=1;_save(step['id'],checkpoint,assert_active,epoch);continue
                if optimized and action.get('action')=='final':
                    from .ai_contracts.responses import action as validate_action
                    validated=validate_action(action)
                    return finish(validated['reply']['text'],bool(validated['reply']['gaps']),'; '.join(validated['reply']['gaps']) or None)
                if action.get('action') == 'done':
                    return finish(action.get('summary', '取材完成'))
                if action.get('action') != 'tool':
                    fail('INVALID_ACTION', '调查必须返回工具动作或完成说明')
                calls = [{'id': str(checkpoint['turn']) + '-json-' + digest([action.get('name'), action.get('arguments', {})])[:24],
                          'name': action.get('name'), 'arguments': action.get('arguments', {})}]
                for extra in dsml[1:]:
                    calls.append({'id': str(checkpoint['turn']) + '-json-' + digest([extra['name'], extra['arguments']])[:24],
                                  'name': extra['name'], 'arguments': extra['arguments']})
                messages.append({'role': 'assistant', 'content': response['text']})
            else:
                return finish(response.get('text', '取材完成'))
            checkpoint['pending'] = {'calls': calls, 'index': 0}
            _save(step['id'], checkpoint, assert_active,epoch)
        pending = checkpoint['pending']
        while pending['index'] < len(pending['calls']):
            assert_active()
            if checkpoint['count'] >= maximum and (not optimized or pending['calls'][pending['index']].get('id') not in checkpoint['counted_call_ids']):
                return finish('调查工具次数到限，保留已读取材料。', True, 'tool_limit')
            call = pending['calls'][pending['index']]
            if call.get('name') not in permitted:
                fail('TOOL_DENIED', '工具不在本次取材允许范围', 403)
            raw_arguments=call.get('arguments')
            parse_error=False
            try:
                arguments = raw_arguments if isinstance(raw_arguments, dict) else json.loads(raw_arguments)
                if not isinstance(arguments,dict):raise ValueError('object required')
            except (ValueError, TypeError, KeyError):
                if not optimized:fail('INVALID_TOOL_ARGUMENTS', '工具参数必须是JSON对象')
                arguments=raw_arguments;parse_error=True
            if optimized:
                actions.admit(checkpoint,{**call,'arguments':arguments},maximum)
                checkpoint['count']=len(checkpoint['counted_call_ids'])
                _save(step['id'],checkpoint,assert_active,epoch)
            try:
                prior_error=db.one("SELECT * FROM tool_observations WHERE step_id=? AND call_id=? AND status='recoverable_error'",(step['id'],call['id']))
                if optimized and not parse_error and not prior_error:
                    from jsonschema import validate as validate_arguments
                    from jsonschema.exceptions import ValidationError as SchemaError
                    definition=next((t.get('function') or t) for t in catalog if (t.get('function') or t)['name']==call['name'])
                    schema=definition.get('parameters')
                    if schema is None:
                        required=definition.get('required',{})
                        optional=definition.get('optional',{})
                        schema={'type':'object','properties':{k:{'type':v} for k,v in {**required,**optional}.items()},'required':list(required),'additionalProperties':False}
                    try:validate_arguments(arguments,schema)
                    except SchemaError:fail('INVALID_TOOL_ARGUMENTS','参数不符合本次目录Schema')
                if prior_error:
                    if prior_error['arguments_blob']!=blob(arguments) or prior_error['tool_name']!=call['name']:fail('TOOL_CALL_CONFLICT','旧调用ID不能改变参数',409)
                    result=unblob(prior_error['result_blob'])
                elif parse_error:fail('INVALID_TOOL_ARGUMENTS','工具参数必须是JSON对象')
                elif optimized and call['name']=='discover_tools':
                    from .tool_selection import discover,name
                    additions,receipt=discover(full_catalog,arguments.get('query',''))
                    expanded=[*catalog,*[t for t in additions if name(t) not in {name(x) for x in catalog}]]
                    if len(db.dumps(expanded).encode())>24000:fail('TOOL_RESULT_TOO_LARGE','扩展目录超过容量')
                    catalog[:]=expanded;checkpoint['selected_catalog']=catalog;permitted.update(name(t) for t in additions)
                    result={'data':{'tools':additions,'selection':receipt}}
                elif call['name'].startswith('mcp__'):
                    from .mcp_integration.bridge import execute as execute_mcp
                    result=execute_mcp(task,call['name'],arguments,call['id'],'collect_materials',step['id'])
                else:
                    result = tools.execute(session['project_id'], step['id'], call['name'], arguments,
                                           call['id'], session.get('target_snapshot_id'))
            except (HTTPException,__import__('pydantic').ValidationError) as error:
                result=(actions.recoverable(checkpoint,{**call,'arguments':arguments},error) if optimized
                        else channel_feedback(checkpoint,call,error))
                with db.transaction():
                    assert_active()
                    prior=db.one('SELECT * FROM tool_observations WHERE step_id=? AND call_id=?',(step['id'],call['id']))
                    if not prior:db.execute('INSERT INTO tool_observations VALUES(?,?,?,?,?,?,?,?,?)',
                        (db.uid(),step['id'],call['id'],call['name'],blob(arguments),blob(result),'recoverable_error',digest(result),digest(full_catalog)))
                    _save(step['id'],checkpoint,assert_active,epoch)
            if result.get('data', {}).get('evidence_id'):
                checkpoint['evidence_ids'].append(result['data']['evidence_id'])
            checkpoint['evidence_ids'].extend(result.get('observed_evidence_ids', []))
            if call['name'] == 'read_writing_materials':
                checkpoint['evidence_ids'].extend(result.get('data', {}).get('compatibility', {}).get('evidence_ids', []))
            observed = db.one('SELECT id FROM tool_observations WHERE step_id=? AND call_id=?', (step['id'], call['id']))
            if observed and observed['id'] not in checkpoint['observations']:
                checkpoint['observations'].append(observed['id'])
            model_result = _model_observation(call['name'], result)
            if native:
                messages.append({'role': 'tool', 'tool_call_id': call['id'], 'content': db.dumps(model_result)})
                if checkpoint['items'] is not None:
                    checkpoint['items'].append({'type': 'function_call_output', 'call_id': call['id'], 'output': db.dumps(model_result)})
            else:
                messages.append({'role': 'user', 'content': db.dumps({'tool_result': model_result})})
            if not optimized:checkpoint['count'] += 1
            pending['index'] += 1
            _save(step['id'], checkpoint, assert_active,epoch)
            if optimized:
                from .task_scheduling import boundary
                boundary(task,{'writing_step_id':step['id'],'pending_index':pending['index']})
        checkpoint['pending'] = None
        checkpoint['turn'] += 1
        _save(step['id'], checkpoint, assert_active,epoch)
    return finish('调查轮数到限，已读取材料保留，未完成范围需要继续补证。', True, 'round_limit')


def _scope(task, section, profile, payload, manifest, budget_limit):
    """Create one idempotent observation owner inside the parent's task budget."""
    project = security.require_project(task['project_id'])
    task_payload = db.loads(task.get('payload'), {})
    limits = [float(project['budget'])]
    for value in (budget_limit, task_payload.get('budget_limit')):
        if value is not None:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                fail('INVALID_POLICY', '取材预算必须是有效正数')
            limits.append(float(value))
    key = digest([VERSION, task['id'], section['id'], payload, manifest, profile['route_fingerprint']])
    with db.transaction():
        prior = db.one("SELECT st.* FROM writing_steps st JOIN writing_sessions s ON s.id=st.session_id WHERE st.task_id=? AND st.input_hash=? AND s.operation='collect_materials' ORDER BY st.iteration DESC LIMIT 1", (task['id'], key))
        if prior:
            session = db.one('SELECT * FROM writing_sessions WHERE id=?', (prior['session_id'],))
            if session['project_id'] != task['project_id']:
                fail('NOT_FOUND', '取材检查点不属于当前项目', 404)
            if prior['state']=='outcome_unknown':
                unknown=db.rows("SELECT id FROM generation_runs WHERE task_id=? AND json_extract(manifest,'$.writing_step_id')=? AND status IN ('pending','sent','outcome_unknown')",(task['id'],prior['id']))
                acknowledged=set(task_payload.get('acknowledged_run_ids',[]))
                if unknown and {run['id'] for run in unknown}<=acknowledged:
                    replacement=db.uid()
                    db.execute("UPDATE writing_steps SET state='abandoned_unknown' WHERE id=?",(prior['id'],))
                    db.execute('INSERT INTO writing_steps VALUES(?,?,?,?,?,?,?,?,?,?)',
                        (replacement,session['id'],prior['stage'],prior['iteration']+1,key,'running',task.get('attempt',0),task['id'],None,None))
                    db.execute("UPDATE writing_sessions SET status='running',updated_at=? WHERE id=?",(db.now(),session['id']))
                    return db.one('SELECT * FROM writing_sessions WHERE id=?',(session['id'],)),db.one('SELECT * FROM writing_steps WHERE id=?',(replacement,))
            return session, prior
        identity, step_id = db.uid(), db.uid()
        epoch = task.get('attempt', 0)
        policy = {'budget_limit': min(limits), 'parent_task_id': task['id'], 'runtime': VERSION}
        db.execute('INSERT INTO writing_sessions VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                   (identity, task['project_id'], section['id'], 'collect_materials', 'running',
                    manifest.get('target_snapshot_id'), db.dumps(manifest), profile['id'], db.dumps(policy), db.now(), db.now()))
        db.execute('INSERT INTO writing_steps VALUES(?,?,?,?,?,?,?,?,?,?)',
                   (step_id, identity, 'investigate', 0, key, 'running', epoch, task['id'], None, None))
        return (db.one('SELECT * FROM writing_sessions WHERE id=?', (identity,)),
                db.one('SELECT * FROM writing_steps WHERE id=?', (step_id,)))


def ensure_scope(task, section, operation, manifest=None, *, stage='writing_flow',
                 input_key=None, budget_limit=None, profile_id=None):
    """Return a stable local checkpoint owner without requesting a model.

    Save small plan/unit/quality records through ``save_scope``. The caller
    chooses its stage and finishes the scope explicitly; no task is enqueued.
    """
    pid = task['project_id']
    own = security.require_section(section['id'])
    if own['project_id'] != pid:
        fail('NOT_FOUND', '章节不属于当前项目', 404)
    body=db.loads(task.get('payload'),{}) if isinstance(task.get('payload'),str) else task.get('payload',{})
    profile = (profiles.get(pid, profile_id) if profile_id else
               profiles.create(pid,{'role':'investigate','configuration':{'route':'gpt','tool_mode':'native'}})
               if body.get('provider_profile')=='gpt' else profiles.current_default(pid))
    payload = {'operation': operation, 'stage': stage, 'input_key': input_key}
    session, step = _scope(task, section, profile, payload, deepcopy(manifest or {}), budget_limit)
    if step['stage'] != stage:
        db.execute('UPDATE writing_steps SET stage=? WHERE id=?', (stage, step['id']))
        step['stage'] = stage
    if step['state'] == 'outcome_unknown':
        raise provider.ProviderError('写作检查点远端结果未知，不能自动重试', unknown=True)
    if session['status'] in ('stale', 'cancelled'):
        fail('INPUT_VERSION_CHANGED', '写作检查点已过期或取消', 409)
    return {'session_id': session['id'], 'step_id': step['id'],
            'state': step['state'], 'lease_epoch': task.get('attempt', 0),
            'task_id': task['id'], 'stage': stage,
            'output': unblob(step['output_blob']) if step.get('output_blob') else None}


def save_scope(task, scope, output, *, status='running'):
    """Atomically save local state while retaining parent lease/cancellation."""
    allowed = {'running', 'completed', 'needs_review', 'budget_blocked', 'failed', 'outcome_unknown'}
    if status not in allowed:
        fail('INVALID_POLICY', '检查点状态无效')
    with db.transaction():
        live = db.one('SELECT * FROM tasks WHERE id=? AND project_id=?', (task['id'], task['project_id']))
        step = db.one('SELECT st.* FROM writing_steps st JOIN writing_sessions s ON s.id=st.session_id WHERE st.id=? AND s.project_id=? AND st.task_id=?',
                      (scope['step_id'], task['project_id'], task['id']))
        if not live or not step or live['attempt'] != task.get('attempt', 0) or live['status'] != 'running':
            fail('STEP_LEASE_EXPIRED', '父任务代次或执行状态已变化', 409)
        if live['cancel_requested']:
            raise InterruptedError('写作任务已取消')
        db.execute('UPDATE writing_steps SET state=?,lease_epoch=?,output_blob=? WHERE id=?',
                   (status, task.get('attempt', 0), blob(output), step['id']))
        db.execute('UPDATE writing_sessions SET status=?,updated_at=? WHERE id=?',
                   (status, db.now(), step['session_id']))
    return {**scope, 'state': status, 'output': output}


def collect(task, section, query, *, operation='generate', initial_context=None,
            initial_manifest=None, max_rounds=3, max_tool_calls=8,
            budget_limit=None, profile_id=None):
    """Collect missing sources on demand; return context/manifest additions only."""
    from .writing_agent.coordinator import assert_lease
    pid = task['project_id']
    owned_section = security.require_section(section['id'])
    if owned_section['project_id'] != pid:
        fail('NOT_FOUND', '章节不属于当前项目', 404)
    head = state(pid)
    profile = profiles.get(pid, profile_id) if profile_id else profiles.current_default(pid)
    payload = {'query': str(query)[:2000], 'operation': operation,
               'section': {key: section.get(key) for key in ('id', 'title', 'kind', 'goal')},
               'context': deepcopy(initial_context or {}),
               'retrieval_policy': {'max_rounds': max_rounds, 'max_tool_calls': max_tool_calls},
               'policy': '只搜索并读取当前问题缺少的材料，不生成正文，不把目录预览、指导资料或个人笔记提升为研究结果。'}
    manifest = {'project_id': pid, 'section_id': section['id'],
                'core_version_id': head['core_version_id'], 'contract_version_id': head['contracts'].get(section['id']),
                'target_snapshot_id': head['target_snapshot_id'],
                'rule_package_id': security.require_project(pid)['rule_package_id'],
                **deepcopy(initial_manifest or {}), 'remote': True}
    session, step = _scope(task, section, profile, payload, manifest, budget_limit)
    if step['state'] == 'completed' and step['output_blob']:
        saved = unblob(step['output_blob'])
        _validate_result(pid, saved)
        return saved
    if step['state'] == 'outcome_unknown':
        raise provider.ProviderError('取材检查点的远端结果未知，不能自动重新请求', unknown=True)
    if session['status'] in ('stale', 'cancelled'):
        fail('INPUT_VERSION_CHANGED', '取材会话已过期或取消', 409)
    with db.transaction():
        db.execute("UPDATE writing_steps SET state='running',lease_epoch=?,error_json=NULL WHERE id=?", (task.get('attempt', 0), step['id']))
        db.execute("UPDATE writing_sessions SET status='running',updated_at=? WHERE id=?", (db.now(), session['id']))
    manifest.update(writing_session_id=session['id'], writing_step_id=step['id'],
                    lease_epoch=task.get('attempt', 0), stage='investigate',
                    writing_parent_task_id=task['id'], writing_runtime=VERSION)
    # The checkpoint identity distinguishes an explicitly acknowledged new
    # attempt while keeping a replay of this step's wire request identical.
    payload={**payload,'research_checkpoint':step['id']}
    system = prompts.BOUNDARY + ' 这是写作取材调查。JSON动作模式每次只输出 {"action":"tool","name":"工具名","arguments":{...}} 或 {"action":"done","summary":"已读依据及剩余缺口"}。先search_writing_materials，再read_writing_materials读取选定候选；具体缺口可用文献原文、章节和已登记证据工具继续核对。检索预览不能作为原文证据。没有代码快照时不请求代码工具。'
    allowed = set(tools.SPECS) - {'request_check', 'record_document_findings'}
    from .mcp_integration.catalog import tools_for_task
    allowed.update(tool['alias'] for tool in tools_for_task(task, 'collect_materials'))
    try:
        result = run_investigation(task, step, session, profile, payload, manifest,
                    system=system, max_rounds=max_rounds, max_tool_calls=max_tool_calls,
                    allowed_tools=allowed)
        finished = _collect_result(pid, session, step, result)
        _validate_result(pid, finished)
        with db.transaction():
            assert_lease(step['id'], task.get('attempt', 0))
            step_state='completed' if finished.get('status')=='completed' else 'limited'
            session_state='completed' if step_state=='completed' else 'incomplete'
            db.execute("UPDATE writing_steps SET state=?,output_blob=? WHERE id=?", (step_state, blob(finished), step['id']))
            db.execute("UPDATE writing_sessions SET status=?,updated_at=? WHERE id=?", (session_state, db.now(), session['id']))
        return finished
    except Exception as error:
        from .task_scheduling import WorkUnitYield
        if isinstance(error,WorkUnitYield):raise
        from .summary_billing import BudgetExceeded
        status = ('cancelled' if isinstance(error, InterruptedError) else
                  'budget_blocked' if isinstance(error, BudgetExceeded) else
                  'outcome_unknown' if isinstance(error, provider.ProviderError) and error.unknown else
                  'stale' if isinstance(error, HTTPException) and error.status_code == 409 else 'failed')
        with db.transaction():
            live = db.one('SELECT lease_epoch FROM writing_steps WHERE id=?', (step['id'],))
            parent=db.one('SELECT attempt FROM tasks WHERE id=?',(task['id'],))
            if live and parent and parent['attempt']==task.get('attempt',0) and live['lease_epoch'] == task.get('attempt', 0):
                db.execute('UPDATE writing_steps SET state=?,error_json=? WHERE id=?', (status, db.dumps({'message': security.redact(error)}), step['id']))
                db.execute('UPDATE writing_sessions SET status=?,updated_at=? WHERE id=?', (status, db.now(), session['id']))
        raise


def _collect_result(pid, session, step, result):
    rows = db.rows('SELECT * FROM tool_observations WHERE step_id=? ORDER BY rowid', (step['id'],))
    materials, bundles = [], []
    manifest = {'writing_research_session_id': session['id'], 'writing_research_step_id': step['id'],
                'evidence_versions': {}, 'permission_stamps': {}, 'file_ids': [], 'resource_refs': [], 'related_revisions': {}}
    for row in rows:
        value = unblob(row['result_blob'])
        materials.append({'tool_name': row['tool_name'], **_model_observation(row['tool_name'], value)})
        if row['tool_name'] == 'read_writing_materials' and isinstance(value.get('data'),dict):
            bundles.append(value['data'])
        if row['tool_name'] in ('read_section', 'read_section_range') and row['status']!='recoverable_error':
            arguments = unblob(row['arguments_blob'])
            manifest['related_revisions'][arguments['section_id']] = arguments['revision_id']
    for identity in result['evidence_ids']:
        item = evidence.get(pid, identity, remote=True)
        manifest['evidence_versions'][identity] = item['origin_version']
        manifest['permission_stamps'][identity] = evidence.permission_stamp(pid, identity)
        if item['payload'].get('file_id'):
            manifest['file_ids'].append(item['payload']['file_id'])
    for bundle in bundles:
        related = bundle.get('source_manifest', bundle.get('manifest', {}))
        manifest['file_ids'].extend(bundle.get('compatibility', {}).get('file_ids', related.get('file_ids', [])))
        manifest['resource_refs'].extend(related.get('resource_refs', []))
    manifest['file_ids'] = sorted(set(manifest['file_ids']))
    manifest['resource_refs'] = list({digest(ref): ref for ref in manifest['resource_refs']}.values())
    status = 'limited' if result['limit_reached'] else 'completed'
    return {**result, 'status': status,
            'context': {'dynamic_materials': materials,
                        'dynamic_research': {'summary': result['summary'], 'status': status,
                                             'unresolved': result.get('unresolved', [])}},
            'manifest': manifest, 'material_bundles': bundles,
            'tool_observations': [{key: row[key] for key in ('id', 'tool_name', 'call_id', 'status')} for row in rows]}


def augment_context(pid, context, manifest, investigation):
    """Carry dynamically read products/guidance into every downstream stage.

    Original research passages already travel as registered evidence. This
    adds the other material classes and their version guards without treating
    a personal note or a teaching example as verified research evidence.
    """
    for key in ('research_questions','research_findings','research_gaps'):
        if key in investigation:context[key]=deepcopy(investigation[key])
    if investigation.get('research_run_id'):manifest['research_run_id']=investigation['research_run_id']
    if not investigation.get('material_bundles'):
        return context
    from . import writing_retrieval
    for bundle in investigation['material_bundles']:
        writing_retrieval.validate(pid,bundle,remote=True)
        patch=writing_retrieval.for_writing(bundle)
        for key in ('references','research_products'):
            existing=context.setdefault(key,[])
            def identity(row):
                return digest(row.get('source_ref')) if row.get('source_ref') else row.get('id',digest(row))
            known={identity(row) for row in existing}
            existing.extend(row for row in patch.get(key,[]) if identity(row) not in known)
        context.setdefault('dynamic_material_catalog',[]).append(writing_retrieval.for_model(bundle))
        context.setdefault('dynamic_guidance',[]).extend(deepcopy(bundle.get('guidance',[])))
        source_manifest=bundle.get('source_manifest',{})
        manifest['resource_refs']=list({digest(ref):ref for ref in [*manifest.get('resource_refs',[]),*source_manifest.get('resource_refs',[])]}.values())
        manifest['file_ids']=sorted(set(manifest.get('file_ids',[]))|set(bundle.get('compatibility',{}).get('file_ids',[])))
        manifest['document_reading_versions']={**manifest.get('document_reading_versions',{}),**source_manifest.get('document_reading_versions',{})}
    return context


def _validate_result(pid, result):
    from .resource_refs import validate
    manifest = result.get('manifest', {})
    if manifest.get('writing_research_step_id'):
        from .mcp_integration.bridge import validate_observations
        validate_observations({'project_id': pid}, manifest['writing_research_step_id'])
    validate(pid, manifest.get('resource_refs', []), remote=True)
    for sid, rid in manifest.get('related_revisions', {}).items():
        from .writing_agent.provenance import revision_permissions
        revision_permissions(pid, rid)
        section = db.one('SELECT current_revision_id FROM sections WHERE id=? AND project_id=?', (sid, pid))
        if not section or section['current_revision_id'] != rid:
            fail('INPUT_VERSION_CHANGED', '取材所读正文版本已变化', 409)
    for identity, version in manifest.get('evidence_versions', {}).items():
        item = evidence.get(pid, identity, remote=True)
        if item['origin_version'] != version or not item['version_current'] or item['validity'] not in ('current', 'historical'):
            fail('INPUT_VERSION_CHANGED', '取材证据已变化', 409)
        if evidence.permission_stamp(pid, identity) != manifest.get('permission_stamps', {}).get(identity):
            fail('SOURCE_ACCESS_REVOKED', '取材证据权限已变化', 403)
    if result.get('material_bundles'):
        from .writing_retrieval import validate as validate_bundle
        for bundle in result['material_bundles']:
            validate_bundle(pid, bundle, remote=True)
