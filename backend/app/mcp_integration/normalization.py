"""Archive first; model views cannot silently imply complete reading."""
import base64
from .. import db, security
from .contracts import digest, canonical, validate_arguments, fail


def normalize(raw, entry, maximum):
    if len(canonical(raw).encode('utf-8')) > maximum: fail('RESULT_TOO_LARGE', '服务返回超出协议结果上限', 409)
    if raw.get('resultType', raw.get('result_type')) == 'input_required' or 'inputRequests' in raw or 'input_requests' in raw:
        return {'schema': 'mcp.result.v1', 'outcome': 'input_required', 'input_request': raw, 'content': [], 'source_refs': []}
    structured = raw.get('structuredContent')
    if structured is not None and entry.get('output_schema') and not raw.get('isError'):
        validate_arguments(entry['output_schema'], structured)
    content = raw.get('content', raw.get('contents', []))
    if entry['kind'] == 'prompt': content = [{'type': 'prompt_message', **message} for message in raw.get('messages', [])]
    items = []; unsupported = []
    for item in content:
        kind = item.get('type', 'resource' if 'uri' in item else 'unknown')
        if kind in ('image', 'audio') or 'blob' in item:
            try: binary = base64.b64decode(item.get('data', item.get('blob')), validate=True)
            except (ValueError, TypeError): fail('RESULT_INVALID', '服务返回无效二进制内容')
            items.append({'kind': kind, 'blob_sha256': security.put_blob(binary), 'mime_type': item.get('mimeType'), 'uri': item.get('uri')})
        elif kind in ('text', 'resource', 'resource_link', 'prompt_message'):
            items.append({'kind': kind, 'data': item})
        else: unsupported.append(kind); items.append({'kind': 'unsupported', 'data': item})
    demonstration = isinstance(structured, dict) and structured.get('demo') is True
    return {'schema': 'mcp.result.v1', 'outcome': 'failed' if raw.get('isError') else 'unsupported_content' if unsupported else 'succeeded' if items or structured is not None else 'empty',
        'content': items, 'structured_data': structured, 'unsupported_types': unsupported,
        'demo': demonstration, 'verification': {'kind': 'demonstration_only' if demonstration else 'external_unverified', 'human_confirmed': False, 'full_text_read': False},
        'read_scope': 'returned_content_only', 'source_refs': [], 'truncation': {'truncated': False}}


def model_view(normalized, maximum):
    value = {k: v for k, v in normalized.items() if k != 'input_request'}
    if len(canonical(value).encode('utf-8')) > maximum:
        return {'call_id': normalized['call_id'], 'outcome': 'needs_narrower_query',
            'message': '原始结果已归档，但完整必要内容超过本次模型输入预算。请缩小查询范围；未提供的内容不能作为已读依据。',
            'read_scope': 'not_provided', 'truncation': {'truncated': True}, 'source_refs': []}
    return value
