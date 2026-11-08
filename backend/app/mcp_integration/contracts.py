"""Host contracts. Remote schemas remain intact and use their declared dialect."""
import hashlib
import json
from decimal import Decimal, InvalidOperation
from typing import Literal
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError


def fail(code, message, status=422):
    raise HTTPException(status, {'code': code, 'message': message})


def canonical(value):
    try: return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    except (ValueError, TypeError, RecursionError): fail('INVALID_JSON', 'JSON含非有限数值、不可编码类型或超深嵌套')


def digest(value):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


def money(value):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0: raise ValueError()
        return amount
    except (InvalidOperation, ValueError, TypeError):
        fail('INVALID_AMOUNT', '金额必须为非负有限十进制数')


class Contract(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    @classmethod
    def model_validate(cls, obj, *args, **kwargs):
        try: return super().model_validate(obj, *args, **kwargs)
        except ValidationError as error:
            # API bodies arrive as dictionaries; report contract failures as
            # client errors without including possibly sensitive input values.
            fields = [str(item['loc'][0]) for item in error.errors(include_input=False) if item['loc']]
            fail('INVALID_CONTRACT', 'MCP合同字段无效：' + ','.join(dict.fromkeys(fields))[:500])


class ServerConfig(Contract):
    name: str = Field(min_length=1, max_length=120)
    transport: Literal['stdio', 'streamable_http'] = 'stdio'
    builtin: bool = False
    free_suite: bool = False
    command: str = Field(default='', max_length=2000)
    args: list[str] = Field(default_factory=list, max_length=100)
    cwd: str = Field(default='', max_length=2000)
    executable_sha256: str = ''
    endpoint: str = Field(default='', max_length=2000)
    allowed_origins: list[str] = Field(default_factory=list, max_length=20)
    allow_private: bool = False
    auth_mode: Literal['none', 'bearer', 'oauth'] = 'none'
    oauth_scopes: str = Field(default='', max_length=2000)
    account_fingerprint: str = Field(default='', max_length=200)
    protocol_mode: Literal['auto', 'legacy', '2026-07-28'] = 'auto'


class OperationPrice(Contract):
    price_per_call: str
    max_cost: str
    currency: Literal['CNY', 'USD']
    pricing_ref: str = Field(min_length=1, max_length=500)


class BindingPolicy(Contract):
    allowed_operations: list[str] = Field(default_factory=list, max_length=500)
    allowed_stages: list[str] = Field(default_factory=lambda: ['research', 'chat', 'collect_materials'])
    resource_scopes: list[str] = Field(default_factory=list, max_length=100)
    write_operations: list[str] = Field(default_factory=list, max_length=200)
    business_ids: list[str] = Field(default_factory=list, max_length=53)
    business_operations: dict[str, str] = Field(default_factory=dict, max_length=53)
    business_argument_maps: dict[str, dict[str, str]] = Field(default_factory=dict, max_length=53)
    job_contracts: dict[str, dict[str, str]] = Field(default_factory=dict, max_length=30)
    required_agent_capabilities: list[Literal['knowledge', 'assets', 'document', 'notes']] = Field(default_factory=lambda: ['knowledge'])
    max_calls: int = Field(default=24, ge=1, le=200)
    max_result_bytes: int = Field(default=8 * 1024 * 1024, ge=1024, le=32 * 1024 * 1024)
    max_model_bytes: int = Field(default=12000, ge=1000, le=100000)
    timeout_seconds: int = Field(default=30, ge=1, le=120)
    max_cost: str = '0'
    price_per_call: str = '0'
    currency: Literal['CNY', 'USD'] = 'CNY'
    pricing_ref: str = Field(default='configured-free', max_length=500)
    operation_prices: dict[str, OperationPrice] = Field(default_factory=dict, max_length=53)
    access_model: Literal['api', 'subscription'] = 'api'
    read_only: bool = True


class Operation(Contract):
    kind: Literal['tool', 'resource', 'resource_template', 'prompt'] = 'tool'
    name: str = Field(min_length=1, max_length=2000)


class CallRequest(Contract):
    binding_id: str
    expected_binding_revision: int = Field(ge=1)
    catalog_id: str
    operation: Operation
    arguments: dict = Field(default_factory=dict)
    purpose: str = Field(default='research', min_length=1, max_length=100)
    source_refs: list[dict] = Field(default_factory=list, max_length=100)
    idempotency_key: str = Field(min_length=1, max_length=200)
    intent_id: str | None = None
    business_id: str | None = None


def validate_schema(schema):
    from jsonschema.validators import validator_for
    if not isinstance(schema, dict): fail('INVALID_SCHEMA', '服务参数Schema须为对象')
    dialect = schema.get('$schema', 'https://json-schema.org/draft/2020-12/schema')
    if dialect not in ('https://json-schema.org/draft/2020-12/schema', 'http://json-schema.org/draft-07/schema#',
                       'https://json-schema.org/draft/2019-09/schema'):
        fail('UNSUPPORTED_SCHEMA', '不支持此JSON Schema方言')
    def inspect(value):
        if isinstance(value, dict):
            for keyword in ('$ref', '$dynamicRef', '$recursiveRef'):
                if keyword in value and (not isinstance(value[keyword], str) or not value[keyword].startswith('#')):
                    fail('UNSUPPORTED_SCHEMA', '不自动读取远程Schema引用')
            for item in value.values(): inspect(item)
        elif isinstance(value, list):
            for item in value: inspect(item)
    inspect(schema)
    try:
        validator = validator_for(schema)
        validator.check_schema(schema)
        return validator(schema)
    except Exception:
        fail('INVALID_SCHEMA', '服务Schema无效')


def validate_arguments(schema, arguments):
    canonical(arguments)
    validator = validate_schema(schema)
    try: errors = list(validator.iter_errors(arguments))
    except Exception: fail('INVALID_SCHEMA', 'Schema包含无法解析的本地引用或约束')
    if errors:
        fail('INVALID_TOOL_ARGUMENTS', '参数不符合已冻结的工具Schema：' + ','.join('.'.join(map(str, e.path)) or '$' for e in errors[:8]))
