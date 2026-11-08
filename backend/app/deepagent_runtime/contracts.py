import hashlib,json
from pathlib import PurePosixPath
from typing import Literal
from fastapi import HTTPException
from pydantic import BaseModel,ConfigDict,Field

RPC='deepagent.rpc.v1'
def digest(value):return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

class ResearchStop(Exception):
    def __init__(self,status,message):
        self.status=status
        self.task_status={'awaiting_input':'incomplete','paused':'incomplete','limited':'incomplete','budget_blocked':'budget_blocked','outcome_unknown':'outcome_unknown','cancelled':'cancelled'}.get(status,'failed')
        super().__init__(message)

class Question(BaseModel):
    model_config=ConfigDict(extra='forbid')
    id:str=Field(min_length=1);question:str=Field(min_length=1);coverage:Literal['covered','partial','missing']='partial';evidence_ids:list[str]=Field(default_factory=list);gap_ids:list[str]=Field(default_factory=list)
    passage_ids:list[str]=Field(default_factory=list)

class Finding(BaseModel):
    model_config=ConfigDict(extra='forbid')
    id:str=Field(min_length=1);statement:str=Field(min_length=1);evidence_ids:list[str]=Field(default_factory=list);passage_ids:list[str]=Field(default_factory=list)
    support:Literal['supported','partial','contradicted','unknown']='partial';conditions:list[str]=Field(default_factory=list)
    section_id:str='';revision_id:str='';node_id:str=''

class Gap(BaseModel):
    model_config=ConfigDict(extra='forbid')
    id:str=Field(min_length=1);question_ids:list[str]=Field(default_factory=list);reason:str;blocking:bool=False;required_action:str='作为限制保留'

class ResearchResultV1(BaseModel):
    model_config=ConfigDict(extra='forbid')
    schema_version:Literal['research.result.v1']='research.result.v1';run_id:str='';status:Literal['completed','limited','partial']='completed';summary:str
    questions:list[Question]=Field(default_factory=list);findings:list[Finding]=Field(default_factory=list)
    contradictions:list[dict]=Field(default_factory=list);gaps:list[Gap]=Field(default_factory=list)
    artifact_ids:list[str]=Field(default_factory=list);provenance_manifest_id:str='';counts:dict=Field(default_factory=dict)
    suggested_edits:list[dict]=Field(default_factory=list,max_length=80)
    read_scope:list[dict]=Field(default_factory=list)
    required_question_ids:list[str]=Field(default_factory=list)
    verification:dict=Field(default_factory=dict)
    expert_reports:list[dict]=Field(default_factory=list)

def virtual_path(value):
    if not isinstance(value,str) or '\\' in value or ':' in value or '%' in value or '\x00' in value:raise HTTPException(422,'研究产物路径无效')
    p=PurePosixPath(value)
    if not p.is_absolute() or '..' in p.parts or str(p)!=value or p.parts[1:2] not in (('research',),('large_tool_results',),('conversation_history',)):raise HTTPException(422,'研究产物路径超出虚拟工作区')
    return value
