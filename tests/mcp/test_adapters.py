import base64
from copy import deepcopy
import pytest
from fastapi import HTTPException
from test_workbench import client, project
from app import db
from app.mcp_integration import adapters, domains
from app.mcp_integration.contracts import validate_arguments


def sample(schema):
    if 'const' in schema: return schema['const']
    if 'enum' in schema: return schema['enum'][0]
    kind = schema.get('type', 'object')
    if isinstance(kind, list): kind = kind[0]
    if kind == 'object': return {key: sample(schema.get('properties', {})[key]) for key in schema.get('required', [])}
    if kind == 'array': return []
    if kind in ('integer', 'number'): return max(1, schema.get('minimum', 1))
    if kind == 'boolean': return False
    return 'synthetic'


@pytest.mark.parametrize('identity', sorted(adapters.CONTRACTS))
def test_each_business_has_executable_input_output_contract(identity):
    spec = adapters.get(identity)
    validate_arguments(spec['input_schema'], sample(spec['input_schema']))
    payload = sample(spec['output_schema'])
    result = adapters.normalize(identity, payload, {'content': []}, 1024 * 1024)
    assert result['business_id'] == identity and result['adapter_version'] == adapters.VERSION
    assert result['domain_data'] == payload and 'note' in result['adoption_targets']
    invalid = deepcopy(payload)
    invalid.pop(spec['output_schema']['required'][0])
    with pytest.raises(HTTPException): adapters.normalize(identity, invalid, {'content': []}, 1024 * 1024)


def test_business_attachment_archived_and_verified_before_import(client):
    pid = project(client)
    payload = {'files': [{'name': 'synthetic.txt', 'content_base64': base64.b64encode(b'synthetic').decode()}]}
    normalized = adapters.normalize('M01', payload, {'content': []}, 1024)
    item = adapters.import_data(normalized, 'file')
    assert 'content_base64' not in item and len(item['blob_sha256']) == 64
    payload['files'][0]['sha256'] = '0' * 64
    with pytest.raises(HTTPException): adapters.normalize('M01', payload, {'content': []}, 1024)
    assert db.one('SELECT COUNT(*) n FROM files')['n'] == 0


def test_all_business_readiness_is_separate_from_contract_implementation(client):
    status = domains.status(project(client))
    assert len(status) == 53 and all(not item['accepted'] for item in status)
    assert all(item['input_schema'] and item['output_schema'] for item in status)
