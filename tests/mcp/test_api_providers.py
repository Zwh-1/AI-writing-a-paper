"""Actual loopback HTTP; no vendor, subscription or paid account is contacted."""
import base64
import io
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
import threading
import pytest
from fastapi import HTTPException
from test_workbench import client, project, file
from test_free_suite import setup_free, call_business
from app import db, tasks, security, resource_refs, credential_service
from app.mcp_integration import providers, adapters, executor, registry, domains, billing


@contextmanager
def api_peer():
    state = {'requests': [], 'response': {'chapters': [{'title': 'API proposal'}], 'methods': []}}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_): pass
        def do_POST(self):
            body = self.rfile.read(int(self.headers['Content-Length']))
            state['requests'].append({'json': json.loads(body), 'key': self.headers.get('Idempotency-Key'), 'auth': self.headers.get('Authorization')})
            if state.get('disconnect'):
                self.connection.shutdown(socket.SHUT_RDWR); self.connection.close(); return
            raw = state.get('raw', json.dumps(state['response']).encode())
            self.send_response(state.get('status', 200)); self.send_header('Content-Length', str(len(raw))); self.send_header('X-Request-Id', 'synthetic-api-receipt'); self.end_headers(); self.wfile.write(raw)
    peer = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    worker = threading.Thread(target=peer.serve_forever, daemon=True); worker.start()
    try: yield f'http://127.0.0.1:{peer.server_port}', state
    finally: peer.shutdown(); peer.server_close(); worker.join(3)


def config(origin, *, metered=False):
    return {'url': origin + '/execute', 'allowed_origins': [origin], 'allow_private': True,
            'access_model': 'metered_api' if metered else 'free_api', 'subscription_required': False,
            'terms_ref': 'synthetic-terms-no-subscription', 'price_per_call': '0.5' if metered else '0',
            'max_cost': '1' if metered else '0', 'currency': 'CNY', 'pricing_ref': 'synthetic-unit-ceiling',
            'request_template': {'input': {'$arguments': '/arguments'}, 'schema': {'$arguments': '/output_schema'}},
            'response_template': {'sections': {'$response': '/chapters'}, 'task_method_map': {'$response': '/methods'}}}


def configure(pid, identity, cfg):
    return providers.configure(pid, identity, {'mode': 'api', 'config': cfg, 'expected_revision': providers.profile(pid, identity)['revision']})


def arguments(identity):
    return {'questions': ['API plan']} if identity == 'M20' else {'image_brief_ref': {'prompt': 'A test diagram'}, 'provider': 'synthetic-images'}


def test_provider_catalog_keeps_business_identity_after_save_and_reload(client):
    pid = project(client)
    root = f'/api/v1/projects/{pid}/integrations/mcp'
    initial = client.get(root + '/providers').json()
    assert next(row for row in initial if row['id'] == 'M01')['revision'] == 0
    first = client.put(root + '/providers/M01', json={
        'mode': 'free', 'config': {'approved_roots': {'资料': 'D:/synthetic'}}, 'expected_revision': 0,
    })
    assert first.status_code == 200
    listed = client.get(root + '/providers').json()
    assert {row['id'] for row in listed} == set(adapters.CONTRACTS)
    selected = next(row for row in listed if row['id'] == 'M01')
    assert selected['profile_id'] == first.json()['id']
    assert selected['config'] == {'approved_roots': {'资料': 'D:/synthetic'}}
    second = client.put(root + '/providers/M01', json={
        'mode': 'free', 'config': {'approved_roots': {'资料': 'D:/updated'}}, 'expected_revision': selected['revision'],
    })
    assert second.status_code == 200
    selected = next(row for row in client.get(root + '/providers').json() if row['id'] == 'M01')
    assert selected['revision'] == 2
    assert selected['profile_id'] == first.json()['id']
    assert selected['config']['approved_roots']['资料'] == 'D:/updated'


def test_free_json_api_maps_real_response_and_archives_upstream_with_once_only_replay(client):
    pid = project(client)
    with api_peer() as (origin, state):
        configure(pid, 'M20', config(origin)); credential_service.write_secret(f'mcp-provider:{pid}:M20', json.dumps({'scheme': 'bearer', 'token': 'synthetic-only'}))
        installed = setup_free(client, pid)
        result = call_business(pid, installed, 'M20', arguments('M20'), 'api-plan')
        assert result['outcome'] == 'succeeded', result
        data = result['result']['domain_data']
        assert data['sections'][0]['title'] == 'API proposal' and data['provider_receipt']['actual_cost'] is None
        assert state['requests'][0]['auth'] == 'Bearer synthetic-only' and state['requests'][0]['key'] == result['id']
        raw_blob = db.one('SELECT raw_blob FROM mcp_results WHERE call_id=?', (result['id'],))['raw_blob']
        raw = json.loads(security.safe_object(raw_blob).read_bytes())
        assert json.loads(base64.b64decode(raw['_api_response']['body_base64'])) == state['response']
        replay = call_business(pid, installed, 'M20', arguments('M20'), 'api-plan')
        assert replay['id'] == result['id'] and len(state['requests']) == 1


def test_metered_api_opt_in_per_operation_budget_and_unknown_cost(client):
    pid = project(client); db.set_setting('expense_currency:' + pid, 'CNY')
    with api_peer() as (origin, state):
        configure(pid, 'M20', config(origin, metered=True)); installed = setup_free(client, pid)
        with pytest.raises(HTTPException) as blocked: call_business(pid, installed, 'M20', arguments('M20'), 'before-opt-in')
        assert blocked.value.detail['code'] == 'FREE_ONLY' and state['requests'] == []
        root = f'/api/v1/projects/{pid}/integrations/mcp'
        assert client.put(root + '/usage-policy', json={'allow_metered_api': True}).status_code == 200
        installed = setup_free(client, pid)
        assert client.get(root + '/usage-policy').json()['allow_metered_api'] is True
        first = call_business(pid, installed, 'M20', arguments('M20'), 'metered-1')
        second = call_business(pid, installed, 'M20', arguments('M20'), 'metered-2')
        third = call_business(pid, installed, 'M20', arguments('M20'), 'metered-3')
        assert first['outcome'] == second['outcome'] == 'succeeded' and third['state'] == 'budget_blocked'
        assert len(state['requests']) == 2 and billing.summary(pid)['totals']['CNY:unknown'] == '1.0'
        local = call_business(pid, installed, 'M28', {'expression': '2+2', 'operation': 'evaluate'}, 'free-next-to-api')
        assert local['outcome'] == 'succeeded' and local['result']['domain_data']['result']['value'] == 4
        client.put(root + '/usage-policy', json={'allow_metered_api': False})
        with pytest.raises(HTTPException): call_business(pid, installed, 'M20', arguments('M20'), 'disabled-again')


@pytest.mark.parametrize('identity', ['M30', 'M40', 'M14'])
def test_subscription_live_profiles_rejected_and_demo_never_contacts_service(client, identity):
    pid = project(client)
    with api_peer() as (origin, state):
        cfg = {**config(origin), 'access_model': 'subscription', 'subscription_required': True}
        with pytest.raises(HTTPException) as denied: configure(pid, identity, cfg)
        assert denied.value.detail['code'] == 'SUBSCRIPTION_DEMO_ONLY'
        providers.configure(pid, identity, {'mode': 'demo', 'config': cfg, 'expected_revision': 0})
        args = arguments('M30') if identity == 'M30' else {'manuscript_snapshot': {}, 'check_kind': 'similarity', 'authorized_account': 'demo'} if identity == 'M40' else {'question': 'demo', 'reference_refs': []}
        assert providers.execute(pid, identity, args)['demo'] is True and not state['requests']
        installed = setup_free(client, pid)
        result = call_business(pid, installed, identity, args, 'subscription-demo-host')
        assert result['result']['demo'] is True and not state['requests']


@pytest.mark.parametrize('identity', ['M30', 'M40'])
def test_images_and_review_api_return_actual_attachments_and_findings(client, identity):
    pid = project(client)
    with api_peer() as (origin, state):
        cfg = config(origin); cfg.pop('response_template')
        if identity == 'M30':
            from PIL import Image
            image = io.BytesIO()
            Image.new('RGB', (128, 128), 'white').save(image, 'PNG')
            state['response'] = {'files': [{'name': 'diagram.png', 'mime_type': 'image/png', 'content_base64': base64.b64encode(image.getvalue()).decode()}], 'request': {'prompt': 'test'}, 'model': 'synthetic-image-api', 'alignment': {'requires_review': True}}
            args = arguments(identity)
        else:
            state['response'] = {'files': [], 'findings': [{'location': 'paragraph-1', 'kind': 'citation_review'}], 'service': 'synthetic-review-api', 'scope': {'paragraphs': 1}, 'checked_at': db.now()}
            args = {'manuscript_snapshot': {'text': 'Synthetic text'}, 'check_kind': 'review', 'authorized_account': 'fixture'}
        configure(pid, identity, cfg); installed = setup_free(client, pid)
        result = call_business(pid, installed, identity, args, identity + '-actual-api')
        assert result['outcome'] == 'succeeded' and result['result']['demo'] is False
        assert len(state['requests']) == 1
        if identity == 'M30':
            plan = domains.preview(pid, result['id'], 'asset'); receipt = domains.import_result(pid, plan)
            assert receipt['objects'][0]['type'] == 'asset'
        else: assert result['result']['domain_data']['findings'][0]['kind'] == 'citation_review'


def test_api_output_schema_failure_retains_response_and_never_retries(client):
    pid = project(client)
    with api_peer() as (origin, state):
        state['response'] = {'wrong_shape': True}
        configure(pid, 'M20', config(origin)); installed = setup_free(client, pid)
        result = call_business(pid, installed, 'M20', arguments('M20'), 'invalid-shape')
        assert result['outcome'] == 'failed'
        assert db.one('SELECT raw_blob FROM mcp_results WHERE call_id=?', (result['id'],))['raw_blob']
        call_business(pid, installed, 'M20', arguments('M20'), 'invalid-shape')
        assert len(state['requests']) == 1
        state['raw'] = b'{"chapters":[],"methods":[],"ignored":NaN}'
        malformed = call_business(pid, installed, 'M20', arguments('M20'), 'nonfinite-json')
        assert malformed['outcome'] == 'failed'
        assert db.one('SELECT raw_blob FROM mcp_results WHERE call_id=?', (malformed['id'],))['raw_blob']


def test_api_disconnect_is_unknown_and_not_resent(client):
    pid = project(client)
    with api_peer() as (origin, state):
        state['disconnect'] = True
        configure(pid, 'M20', config(origin)); installed = setup_free(client, pid)
        result = call_business(pid, installed, 'M20', arguments('M20'), 'lost-response')
        assert result['state'] == 'outcome_unknown'
        call_business(pid, installed, 'M20', arguments('M20'), 'lost-response')
        assert len(state['requests']) == 1


def test_api_original_eight_mapping_uses_same_executor_and_bounded_source_expansion(client):
    pid = project(client); source = file(client, pid, 'Only synthetic approved input')
    with api_peer() as (origin, state):
        cfg = config(origin); cfg.pop('request_template'); cfg.pop('response_template'); cfg['include_sources'] = True
        state['response'] = {'passages': [], 'findings': [], 'unresolved': []}
        configure(pid, 'M14', cfg); installed = setup_free(client, pid)
        result = call_business(pid, installed, 'M14', {'question': 'read', 'reference_refs': [], 'read_budget': {'source': resource_refs.make(pid, 'file', source['id'])}}, 'original-eight-api')
        assert result['outcome'] == 'succeeded', result
        assert base64.b64decode(state['requests'][0]['json']['sources'][0]['content_base64']) == b'Only synthetic approved input'


def test_api_config_rejects_unknown_terms_and_inline_secrets_and_unapproved_targets(client):
    pid = project(client)
    with api_peer() as (origin, state):
        for delta in ({'subscription_required': True}, {'terms_ref': ''}, {'access_model': 'unknown'}, {'url': origin + '/execute?api_key=secret'}, {'url': 'http://127.0.0.1:1/other'}):
            with pytest.raises(HTTPException): configure(pid, 'M20', {**config(origin), **delta})
        assert state['requests'] == []


def test_chat_json_api_stringifies_context_and_parses_candidate(client):
    pid = project(client)
    with api_peer() as (origin, state):
        cfg = {**config(origin), 'request_template': {'model': 'synthetic-chat', 'messages': [{'role': 'user', 'content': {'$json': {'$arguments': ''}}}]},
               'response_template': {'$parse_json': {'$response': '/choices/0/message/content'}}}
        state['response'] = {'choices': [{'message': {'content': json.dumps({'sections': [{'title': 'Chat JSON candidate'}], 'task_method_map': []})}}]}
        configure(pid, 'M20', cfg); installed = setup_free(client, pid)
        result = call_business(pid, installed, 'M20', arguments('M20'), 'chat-json')
        assert result['outcome'] == 'succeeded'
        assert json.loads(state['requests'][0]['json']['messages'][0]['content'])['arguments'] == arguments('M20')
        assert result['result']['domain_data']['sections'][0]['title'] == 'Chat JSON candidate'


def test_api_profile_changes_and_source_permissions_are_rechecked_before_send(client):
    pid = project(client)
    with api_peer() as (origin, state):
        configure(pid, 'M20', config(origin)); installed = setup_free(client, pid)
        binding = registry.binding(pid, installed['binding_id'])
        body = {'binding_id': binding['id'], 'expected_binding_revision': binding['revision'], 'catalog_id': installed['catalog_id'], 'arguments': arguments('M20'), 'purpose': 'research', 'source_refs': [], 'idempotency_key': 'frozen-api'}
        pending = adapters.prepare(pid, 'M20', body)
        configure(pid, 'M20', {**config(origin), 'terms_ref': 'updated-terms'})
        tasks.run_one(pending['task_id'])
        assert executor.get(pid, pending['id'])['outcome'] is None and state['requests'] == []
        with pytest.raises(HTTPException): providers.execute(pid, 'M20', arguments('M20'))
        other = project(client, 'Other project'); foreign = file(client, other)
        installed = setup_free(client, pid)
        with pytest.raises(HTTPException):
            call_business(pid, installed, 'M20', {**arguments('M20'), 'method_refs': [resource_refs.make(other, 'file', foreign['id'])]}, 'cross-project-api')
        assert state['requests'] == []


def test_api_durable_response_recovers_without_another_http_request(client, monkeypatch):
    from test_recovery import expire
    pid = project(client)
    with api_peer() as (origin, state):
        configure(pid, 'M20', config(origin)); installed = setup_free(client, pid)
        binding = registry.binding(pid, installed['binding_id'])
        call = adapters.prepare(pid, 'M20', {'binding_id': binding['id'], 'expected_binding_revision': binding['revision'], 'catalog_id': installed['catalog_id'], 'arguments': arguments('M20'), 'purpose': 'research', 'source_refs': [], 'idempotency_key': 'api-durable-response'})
        original = executor.commit_response
        class ProcessExit(BaseException): pass
        def crash(*args, **kwargs): raise ProcessExit()
        monkeypatch.setattr(executor, 'commit_response', crash)
        with pytest.raises(ProcessExit): tasks.run_one(call['task_id'])
        assert executor.get(pid, call['id'])['state'] == 'response_received'
        monkeypatch.setattr(executor, 'commit_response', original)
        expire(call['task_id']); tasks.run_one(call['task_id'])
        assert executor.get(pid, call['id'])['outcome'] == 'succeeded' and len(state['requests']) == 1
