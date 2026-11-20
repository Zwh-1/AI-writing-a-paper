"""Packing reduces HTTP calls while retaining coverage, recovery and old policies."""
from copy import deepcopy

import pytest
from fastapi import HTTPException

from test_workbench import client, project  # noqa: F401
from test_writing_flow_integration import writing_project  # noqa: F401
from test_five_format_attempts import _semantic_setup
from app import db, provider, review_batching, tasks, writing_flow
from app.ai_runtime import policy


def _configured(env, output=16384):
    db.set_setting('provider', {**provider.config(), 'max_output_tokens': output,
                              'context_limit': 300000})
    return _semantic_setup(env)


def _historical(task):
    body = db.loads(task['payload'])
    body['ai_runtime'].pop('review_batching_version', None)
    task['payload'] = db.dumps(body)
    db.execute('UPDATE tasks SET payload=? WHERE id=?', (task['payload'], task['id']))


@pytest.mark.parametrize('output,expected', [(4096, (16, 32)), (8192, (16, 32)),
                                           (16384, (32, 64)), (65536, (32, 64))])
def test_output_reservation_bounds_merging_without_unbounded_groups(writing_project, output, expected):
    task, *_ = _configured(writing_project, output)
    assert review_batching.size(task, 'semantic', 16, output) == expected[0]
    assert review_batching.size(task, 'discourse', 32, output) == expected[1]
    _historical(task)
    assert review_batching.size(task, 'semantic', 16, output) == 16
    assert review_batching.size(task, 'discourse', 32, output) == 32


@pytest.mark.parametrize('historical,expected', [(False, [32, 32, 32, 3]),
                                               (True, [16, 16, 16, 16, 16, 16, 3])])
def test_99_claims_are_all_verified_and_repeat_uses_saved_responses(writing_project, historical, expected):
    env = writing_project
    task, section, context, manifest, paragraph, local = _configured(env)
    if historical:
        _historical(task)
    claim = local['claim_checks'][0]
    local['claim_checks'] = [{**deepcopy(claim), 'claim_id': f'claim-{i}'} for i in range(99)]
    result = writing_flow._semantic(task, section, [paragraph], context, manifest, local)
    requests = [request for _, request in env['sent'] if request.get('operation') == 'verify_claim_batch']
    assert sorted(len(request['claims']) for request in requests) == sorted(expected)
    assert result['coverage_complete']
    assert {row['claim_id'] for row in result['claims']} == {f'claim-{i}' for i in range(99)}
    assert all(row['quote_verified'] for row in result['claims'])
    sent = len(env['sent'])
    resumed = writing_flow._semantic(task, section, [paragraph], context, manifest, local)
    assert resumed['claims'] == result['claims']
    assert len(env['sent']) == sent


@pytest.mark.parametrize('historical,expected', [(False, [64, 64, 27]),
                                               (True, [32, 32, 32, 32, 27])])
def test_155_rules_keep_exact_coverage_and_only_one_organization_review(writing_project, historical, expected):
    env = writing_project
    task, section, context, manifest, paragraph, _ = _configured(env)
    if historical:
        _historical(task)
    context['rule_applications'] = [{'id': f'rule-{i}', 'statement': '明确保留依据范围。',
                                     'modality': 'mandatory'} for i in range(155)]
    result = writing_flow._discourse(task, section, [paragraph, deepcopy(paragraph)], context, manifest)
    requests = [request for _, request in env['sent'] if request.get('operation') == 'review_candidate_discourse']
    assert sorted(len(request['rule_applications']) for request in requests) == sorted(expected)
    assert sum(request['review_paragraph_organization'] for request in requests) == 1
    assert result['coverage_complete'] and result['rule_coverage_complete']
    assert {row['rule_id'] for row in result['rule_reviews']} == {f'rule-{i}' for i in range(155)}
    assert all(row['status'] == 'satisfied' for row in result['rule_reviews'])


def test_packed_groups_still_shrink_to_exact_input_capacity(writing_project, monkeypatch):
    task, section, context, manifest, paragraph, local = _configured(writing_project)
    claim = local['claim_checks'][0]
    local['claim_checks'] = [{**deepcopy(claim), 'claim_id': f'claim-{i}'} for i in range(33)]
    original = writing_flow._stage_fits
    attempted = []

    def fits(system, request, meta):
        attempted.append(len(request['claims']))
        return len(request['claims']) <= 16 and original(system, request, meta)

    monkeypatch.setattr(writing_flow, '_stage_fits', fits)
    result = writing_flow._semantic(task, section, [paragraph], context, manifest, local)
    assert 32 in attempted
    assert result['coverage_complete'] and len(result['claims']) == 33
    assert all(len(request['claims']) <= 16 for _, request in writing_project['sent'])


def test_merged_review_does_not_reuse_revoked_source(writing_project):
    env = writing_project
    task, section, context, manifest, paragraph, local = _configured(env)
    writing_flow._semantic(task, section, [paragraph], context, manifest, local)
    sent = len(env['sent'])
    assert env['client'].patch(f'/api/v1/files/{env["file"]["id"]}', json={'egress': 'local_only'}).status_code == 200
    with pytest.raises((HTTPException, ValueError)):
        writing_flow._semantic(task, section, [paragraph], context, manifest, local)
    assert len(env['sent']) == sent


def test_protocol_inheritance_cannot_upgrade_historical_batch_boundaries(writing_project):
    task, *_ = _configured(writing_project)
    assert policy.frozen(task)['review_batching_version'] == review_batching.VERSION
    _historical(task)
    with policy.inherit_protocol(task):
        child = tasks.enqueue(task['project_id'], 'support_check', {'instruction': 'synthetic'})
    assert 'review_batching_version' not in policy.frozen(child)


def test_unknown_batch_protocol_is_rejected(client):
    protocol = policy.new_protocol()
    protocol['review_batching_version'] = 'unsupported'
    with pytest.raises(HTTPException, match='批次合并'):
        policy.validate(protocol)


def test_output_reduction_cannot_repartition_completed_paid_groups(writing_project):
    env = writing_project
    task, section, context, manifest, paragraph, local = _configured(env)
    claim = local['claim_checks'][0]
    local['claim_checks'] = [{**deepcopy(claim), 'claim_id': f'claim-{i}'} for i in range(33)]
    previous = writing_flow._semantic(task, section, [paragraph], context, manifest, local)
    sent = len(env['sent'])
    db.set_setting('provider', {**provider.config(), 'max_output_tokens': 8192})
    result = writing_flow._semantic(task, section, [paragraph], context, manifest, local)
    assert result['claims'] == previous['claims']
    assert len(env['sent']) == sent


def test_context_capacity_change_does_not_replan_paid_groups(writing_project):
    env = writing_project
    task, section, context, manifest, paragraph, local = _configured(env)
    claim = local['claim_checks'][0]
    local['claim_checks'] = [{**deepcopy(claim), 'claim_id': f'claim-{i}'} for i in range(33)]
    previous = writing_flow._semantic(task, section, [paragraph], context, manifest, local)
    sent = len(env['sent'])
    db.set_setting('provider', {**provider.config(), 'context_limit': 17000})
    result = writing_flow._semantic(task, section, [paragraph], context, manifest, local)
    assert result['claims'] == previous['claims']
    assert len(env['sent']) == sent


def test_missing_saved_plan_cannot_silently_resend_paid_groups(writing_project):
    env = writing_project
    task, section, context, manifest, paragraph, local = _configured(env)
    writing_flow._semantic(task, section, [paragraph], context, manifest, local)
    sent = len(env['sent'])
    db.execute("DELETE FROM settings WHERE key LIKE 'review_batch_plan:%'")
    with pytest.raises(HTTPException, match='批次计划缺失'):
        writing_flow._semantic(task, section, [paragraph], context, manifest, local)
    assert len(env['sent']) == sent


def test_many_task_points_or_smaller_request_output_keep_smaller_groups(writing_project):
    task, section, context, manifest, paragraph, local = _configured(writing_project)
    assert review_batching.size(task, 'semantic', 16, 16384, point_count=25) == 16
    local['claim_checks'] = [{**deepcopy(local['claim_checks'][0]), 'claim_id': f'claim-{i}'} for i in range(33)]
    manifest['request_options'] = {'max_output_tokens': 8192}
    writing_flow._semantic(task, section, [paragraph], context, manifest, local)
    assert all(len(request['claims']) <= 16 for _, request in writing_project['sent'])


@pytest.mark.parametrize('limit_source', ['provider', 'request'])
def test_partial_plan_reuses_completed_group_before_blocking_smaller_fresh_output(writing_project, monkeypatch, limit_source):
    env = writing_project
    policy.save({'max_parallel_checks': 1})
    task, section, context, manifest, paragraph, local = _configured(env)
    claim = local['claim_checks'][0]
    local['claim_checks'] = [{**deepcopy(claim), 'claim_id': f'claim-{i}'} for i in range(33)]
    original = tasks.model_call

    def offline(task, system, user, meta, images=None):
        if meta.get('writing_unit_index') == 32:
            raise HTTPException(503, 'synthetic offline before send')
        return original(task, system, user, meta, images)

    monkeypatch.setattr(tasks, 'model_call', offline)
    with pytest.raises(HTTPException, match='synthetic offline'):
        writing_flow._semantic(task, section, [paragraph], context, manifest, local)
    assert len(env['sent']) == 1
    monkeypatch.setattr(tasks, 'model_call', original)
    if limit_source == 'provider':
        db.set_setting('provider', {**provider.config(), 'max_output_tokens': 8192})
    else:
        manifest['request_options'] = {'max_output_tokens': 8192}
    with pytest.raises(HTTPException, match='输出容量低于'):
        writing_flow._semantic(task, section, [paragraph], context, manifest, local)
    assert len(env['sent']) == 1


@pytest.mark.parametrize('count,oversized', [(65, True), (769, False)])
def test_incomplete_rule_plan_never_dispatches_or_reads_missing_batch_results(writing_project, monkeypatch, count, oversized):
    task, section, context, manifest, paragraph, _ = _configured(writing_project)
    context['rule_applications'] = [{'id': f'rule-{i}', 'statement': '明确保留依据范围。',
                                     'modality': 'mandatory'} for i in range(count)]
    if oversized:
        original = writing_flow._stage_fits
        monkeypatch.setattr(writing_flow, '_stage_fits', lambda system, request, meta:
            all(row['id'] != 'rule-64' for row in request['rule_applications']) and original(system, request, meta))
    result = writing_flow._discourse(task, section, [paragraph, deepcopy(paragraph)], context, manifest)
    assert not result['coverage_complete'] and not result['rule_coverage_complete']
    assert not writing_project['sent']
    assert result['batches'][0]['status'] == 'not_dispatched'
    assert any(row['kind'] == 'discourse_review_incomplete' for row in result['findings'])
    assert not db.rows("SELECT key FROM settings WHERE key LIKE 'review_batch_plan:%'")
