"""Bounded discourse repairs retain raw outputs and never retry uncertain sends."""
import pytest
from fastapi import HTTPException

from test_workbench import client  # noqa: F401
from test_writing_flow_integration import writing_project, response  # noqa: F401
from test_writing_flow_safety import _running, _basis
from app import db, provider, security, writing_flow


@pytest.mark.parametrize('layout', ['legacy', 'cache_v2'])
@pytest.mark.parametrize('always_invalid', [False, True])
def test_discourse_repairs_are_bounded_retained_and_replayed(writing_project, monkeypatch, layout, always_invalid):
    task = _running(writing_project, prompt_layout_version=layout)
    context, manifest = _basis(writing_project)
    context['rule_applications'] = []
    paragraphs = [{'text': '本段说明设计条件。'}, {'text': '下一段解释适用范围。'}]
    calls = []
    broken = r'{\n "coverage_complete": true, "findings": []}'

    def transport(system, user, images=None):
        request = db.loads(user)
        calls.append(request)
        if always_invalid or len(calls) == 1:
            return response({}) | {'text': broken}
        return response({'coverage_complete': True, 'findings': [{
            'paragraph_index': 1, 'excerpt': paragraphs[1]['text'], 'kind': 'argument',
            'message': '应具体说明这些适用条件。'}], 'summary': '仅审查本节。'})

    monkeypatch.setattr(provider, 'generate', transport)
    section = security.require_section(writing_project['sid'])
    result = writing_flow._discourse(task, section, paragraphs, context, manifest)
    count = 3 if always_invalid else 2
    assert len(calls) == count
    assert result['coverage_complete'] is (not always_invalid)
    attempts = result['batches'][0]['format_attempts']
    assert len(attempts) == count and attempts[0]['valid'] is False
    if always_invalid:
        assert result['status'] == 'incomplete'
        assert any(f['kind'] == 'discourse_review_incomplete' for f in result['findings'])
    else:
        assert result['findings'][0]['kind'] == 'argument'
    assert all(c['candidate_paragraphs'] == calls[0]['candidate_paragraphs'] for c in calls)
    rows = db.rows('SELECT status,manifest FROM generation_runs WHERE task_id=?', (task['id'],))
    assert len(rows) == count and all(row['status'] == 'completed' for row in rows)
    first = next(db.loads(row['manifest']) for row in rows
                 if db.loads(row['manifest']).get('writing_stage') == 'discourse_review')
    assert security.safe_object(first['output_blob']).read_text(encoding='utf-8') == broken
    again = writing_flow._discourse(task, section, paragraphs, context, manifest)
    assert again['coverage_complete'] == result['coverage_complete']
    assert len(calls) == count  # Cache replay does not buy more format attempts.


@pytest.mark.parametrize('mode', ['unknown', 'partial', 'transport_phase', 'budget', 'cancel'])
def test_discourse_repairs_propagate_send_and_policy_failures(monkeypatch, mode):
    if mode in ('budget', 'cancel'):
        error = HTTPException(409, mode)
    else:
        error = provider.ProviderError('original failure', unknown=mode == 'unknown',
                                       response_result={} if mode == 'partial' else None)
        if mode == 'transport_phase':
            error.failure_phase = 'connect_before_http'
    calls = []

    def fail(*args, **kwargs):
        calls.append(kwargs['stage'])
        raise error

    monkeypatch.setattr(writing_flow, '_cached_call', fail)
    with pytest.raises(type(error)) as raised:
        writing_flow._discourse_format_response({}, 'review', {}, {}, [{'text': '原句。'}], [], 0)
    assert raised.value is error and calls == ['discourse_review']


def test_discourse_repair_rejects_invented_quotes_and_preserves_batch(monkeypatch):
    requests = []
    applications = [{'id': 'only-this-rule'}]
    request = {'candidate_paragraphs': [{'text': '真实原句。'}], 'rule_applications': applications,
               'rule_review_batch': {'index': 2, 'total': 2, 'rule_ids': ['only-this-rule']}}

    def invalid(task, system, active, manifest, **kwargs):
        requests.append((active, kwargs))
        return {'run_id': str(len(requests)), 'text': db.dumps({'coverage_complete': True,
            'findings': [{'paragraph_index': 0, 'excerpt': '凭空捏造的引句。',
                          'kind': 'argument', 'message': '无效发现。'}]})}

    monkeypatch.setattr(writing_flow, '_cached_call', invalid)
    review, attempts, _ = writing_flow._discourse_format_response(
        {}, 'review', request, {}, request['candidate_paragraphs'], applications, 1)
    assert review is None and len(attempts) == 3
    assert all(not a['valid'] for a in attempts)
    assert [kwargs['index'] for _, kwargs in requests] == [1, 2, 3]
    assert all(active['rule_applications'] == applications for active, _ in requests)
    assert all(active['rule_review_batch'] == request['rule_review_batch'] for active, _ in requests)
