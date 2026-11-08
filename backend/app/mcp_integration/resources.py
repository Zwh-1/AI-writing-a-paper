"""Expand MCP resource templates with the SDK's RFC 6570 implementation."""
from urllib.parse import unquote, urlsplit
from .contracts import fail, validate_arguments


def template_schema(template):
    from mcp.shared.uri_template import UriTemplate
    parsed = UriTemplate.parse(template, max_variables=30, max_length=2000)
    return {'type': 'object', 'properties': {v.name: {'type': 'string', 'maxLength': 2000} for v in parsed.variables},
            'required': [v.name for v in parsed.variables if v.operator not in ('?', '&', ';')], 'additionalProperties': False}


def expand(template, arguments):
    from mcp.shared.uri_template import UriTemplate
    validate_arguments(template_schema(template), arguments)
    uri = UriTemplate.parse(template).expand(arguments)
    parsed = urlsplit(uri)
    decoded = unquote(parsed.path)
    if len(uri) > 8000 or '\\' in decoded or any(part in ('.', '..') for part in decoded.split('/')) or any(ord(char) < 32 for char in uri):
        fail('RESOURCE_DENIED', '资源URI含不允许的路径或字符', 403)
    return uri
