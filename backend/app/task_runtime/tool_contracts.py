"""Canonical tool contracts shared by native, JSON, LangChain and MCP adapters."""
from copy import deepcopy


def name(tool):
    value=tool.get('function') if isinstance(tool,dict) else None
    value=value if isinstance(value,dict) else tool
    return value.get('name') if isinstance(value,dict) else None


def input_schema(tool):
    value=tool.get('function') if isinstance(tool,dict) else None
    value=value if isinstance(value,dict) else tool
    if not isinstance(value,dict):return {'type':'object','properties':{},'additionalProperties':False}
    schema=value.get('input_schema') or value.get('parameters')
    if isinstance(schema,dict):return deepcopy(schema)
    required=value.get('required') if isinstance(value.get('required'),dict) else {}
    optional=value.get('optional') if isinstance(value.get('optional'),dict) else {}
    return {'type':'object','properties':{k:{'type':v} for k,v in {**required,**optional}.items()},'required':list(required),'additionalProperties':False}


def output_schema(tool):
    value=tool.get('function') if isinstance(tool,dict) else None
    value=value if isinstance(value,dict) else tool
    return deepcopy(value.get('output_schema') or {'type':'object'}) if isinstance(value,dict) else {'type':'object'}


def canonical_contract(tool):
    value=tool.get('function') if isinstance(tool,dict) else None
    value=value if isinstance(value,dict) else tool
    value=value if isinstance(value,dict) else {}
    contract={
        'name':name(tool),
        'description':str(value.get('description','')),
        'input_schema':input_schema(tool),
        'output_schema':output_schema(tool),
        'preconditions':list(value.get('preconditions') or []),
        'produces':list(value.get('produces') or []),
        'evidence_class':value.get('evidence_class','derived'),
        'read_only':bool(value.get('read_only',value.get('readOnlyHint',False))),
        'idempotent':bool(value.get('idempotent',True)),
        'side_effects':list(value.get('side_effects') or []),
        'required_capabilities':list(value.get('required_capabilities') or []),
    }
    return contract


def is_write(tool):
    value=tool.get('function') if isinstance(tool,dict) else None
    value=value if isinstance(value,dict) else tool
    if not isinstance(value,dict):return False
    if value.get('destructiveHint') is True or value.get('host_write') is True:return True
    if value.get('read_only') is False:return True
    effects=value.get('side_effects') or []
    return any(effect in ('project_write','external_write','publish','delete','send','execute') for effect in effects)


def is_read_only(tool):
    return not is_write(tool)
