"""Lossless review JSON decoding and explicit receipts for undeclared coverage."""
import json,re
from copy import deepcopy
from typing import Literal
from pydantic import Field,StrictBool,ValidationError,field_validator
from pydantic.json_schema import SkipJsonSchema
from .. import provider
from .models import Strict,Verification,Finding

REVIEW_STAGES={'paper_chunk','paper_chunk_coverage','paper_cross_passages','paper_cross_coverage','paper_navigation'}
AUXILIARY_NOTE_FIELDS=('findings_note','coverage_complete_note','note')
KEYS={'findings','coverage_complete','summary','requests','receipts',*AUXILIARY_NOTE_FIELDS}


def _unique_object(pairs):
    result={}
    for key,value in pairs:
        if key in result:
            # Some completed reviews repeat this optional, empty location.
            # Its identical value carries no distinct judgment to discard.
            if key=='sentence_id' and result[key]==value=='':continue
            raise ValueError('审查响应有重复JSON键，不能丢弃其中一项')
        result[key]=value
    return result


def parse(text):
    """Merge only complete disjoint review objects; keep every field and finding."""
    if not isinstance(text,str):raise ValueError('审查正文须为字符串')
    cleaned=text.strip().strip('\ufeff\u200b\u200c\u200d').strip()
    cleaned=re.sub(r'^(?:```|~~~)(?:json)?\s*','',cleaned,flags=re.I)
    cleaned=re.sub(r'(?:```|~~~)\s*$','',cleaned).strip()
    start=cleaned.find('{')
    if start<0:return provider.parse_json(text)
    decoder=json.JSONDecoder(object_pairs_hook=_unique_object)
    values=[];position=start
    while position<len(cleaned):
        try:value,end=decoder.raw_decode(cleaned,position)
        except json.JSONDecodeError:
            if values:raise ValueError('审查响应含未完成或多余的JSON片段，不能只取首个对象') from None
            # Retain legacy tolerance for a single malformed object, but never
            # fall back after a complete object has already been observed.
            value=provider.parse_json(text)
            return _declared_type(value)
        if not isinstance(value,dict):raise ValueError('审查响应必须是JSON对象')
        values.append(value);position=end
        while position<len(cleaned) and cleaned[position].isspace():position+=1
    result={}
    for value in values:
        if len(values)>1 and set(value)-KEYS:
            raise ValueError('多对象响应超出审查契约，不能自动合并')
        if set(value)&set(result):raise ValueError('多对象审查响应含重复字段，不能自动选择')
        result.update(value)
    return _declared_type(result)


def _declared_type(value):
    if isinstance(value,dict) and 'coverage_complete' in value and type(value['coverage_complete']) is not bool:
        raise ValueError('覆盖声明必须明确为JSON布尔值')
    return value


class BlockReceipt(Strict):
    node_id:str=Field(min_length=1)
    read:StrictBool
    reason:str=Field(min_length=1,max_length=500)


class PaperFinding(Finding):
    suggested_revision:str|None=Field(default=None,max_length=4000)

    @field_validator('node_id','sentence_id',mode='before')
    @classmethod
    def optional_location(cls,value):
        # Null carries the same unlocated meaning as the existing omitted
        # field default. Never infer an identity or alter required receipts.
        return '' if value is None else value


class PaperVerification(Verification):
    findings:list[PaperFinding]=Field(default_factory=list,max_length=150)
    # Preserve optional returned commentary locally without changing the frozen
    # requested contract or invalidating successful exact review cache keys.
    note:SkipJsonSchema[str|None]=Field(default=None,max_length=20000)
    findings_note:SkipJsonSchema[str|None]=Field(default=None,max_length=20000)
    coverage_complete_note:SkipJsonSchema[str|None]=Field(default=None,max_length=20000)


class CoverageResponse(PaperVerification):
    coverage_complete:StrictBool
    summary:str=Field(min_length=1,max_length=4000)
    receipts:list[BlockReceipt]=Field(min_length=1,max_length=2000)


def validate_receipts(value,expected):
    parsed=CoverageResponse.model_validate(value).model_dump(exclude_none=True)
    ids=[row['node_id'] for row in parsed['receipts']]
    if len(ids)!=len(set(ids)) or set(ids)!=set(expected):
        raise ValueError('覆盖回执须逐一且仅一次对应全部实际正文块')
    if parsed['coverage_complete'] and any(not row['read'] for row in parsed['receipts']):
        raise ValueError('存在未读正文块，不能声明覆盖完整')
    return parsed


COVERAGE_NOTE='''本次是对上一份审查漏填覆盖声明的实际补审。重新逐一阅读本次全部passages及相关来源，保留上一份全部发现，不得把未读当成已读。每个实际正文块（含完整表格和标题）必须且只能返回一条receipts；read只表示已完成本次文字与所给来源的核对，不证明所有论断真实。无法读取或核对则read为false并说明原因，coverage_complete也为false。只返回一个完整JSON对象：{"receipts":[{"node_id":"本次给定ID","read":true,"reason":"本块实际核对内容与限制"}],"findings":[新增发现],"coverage_complete":true,"summary":"实际复核范围与仍有限制"}。不要省略receipts、coverage_complete或summary，不要重述上一份发现。'''


def coverage_note(stage,block_count):
    if stage=='paper_cross_passages' and block_count>40:
        return COVERAGE_NOTE+' 本批正文块较多，每条reason用8至15个汉字概括实际核对主题；完整列齐全部node_id与read，不得合并或省略。findings只列新发现的实质矛盾，不重报已有发现；summary简述本批范围与限制，必须保留显式coverage_complete。'
    return COVERAGE_NOTE


def coverage_batches(task, initial_run_id, passages, cfg):
    """Freeze output-sized receipt batches; never replan a paid legacy slot."""
    from .. import db
    from .common import digest
    expected=[row['node_id'] for row in passages]
    key='paper_coverage_plan:'+digest([task['id'],initial_run_id,expected])
    saved=db.setting(key)
    if saved is not None:
        if saved.get('node_ids')!=expected or saved.get('output_limit',0)>int(cfg['max_output_tokens']):
            raise ValueError('覆盖补审计划或输出容量已变化；保留已完成回执，恢复原容量后继续')
        sizes=saved['sizes']
    else:
        previous=db.one("SELECT id FROM generation_runs WHERE task_id=? AND json_extract(manifest,'$.coverage_followup_for')=? LIMIT 1",
                        (task['id'],initial_run_id)) if initial_run_id else None
        maximum=max(1,(int(cfg['max_output_tokens'])-1024)//96)
        sizes=[len(passages)] if previous or len(passages)<=maximum else [min(maximum,len(passages)-i) for i in range(0,len(passages),maximum)]
        if len(sizes)>1:
            db.set_setting(key,{'node_ids':expected,'sizes':sizes,'output_limit':int(cfg['max_output_tokens']),
                                'project_id':task['project_id'],'task_id':task['id']})
    if any(type(size) is not int or size<=0 for size in sizes) or sum(sizes)!=len(passages):
        raise ValueError('覆盖补审计划不完整，不能发送部分范围')
    offset=0;result=[]
    for size in sizes:
        result.append(passages[offset:offset+size]);offset+=size
    return result


class SeverityCorrection(Strict):
    finding_index:int=Field(ge=0,strict=True)
    severity:Literal['blocker','warning','info']
    reason:str=Field(min_length=1,max_length=1000)


class SeverityCorrections(Strict):
    severities:list[SeverityCorrection]=Field(min_length=1,max_length=150)


SEVERITY_REPAIR_NOTE='仅修复已返回审查中不合法的severity枚举。依据给定发现的原文判断严重程度，只能选blocker、warning或info；不要重新审查、删改发现、改变覆盖声明或声称已人工通过。只返回JSON对象：{"severities":[{"finding_index":给定索引,"severity":"warning","reason":"分类理由"}]}。每个给定索引必须且只能返回一次，不添加其他索引。'


def verification_with_severity_repair(value, repair, *, response_model=PaperVerification):
    """Ask for an explicit model classification only for invalid severity fields."""
    try:
        return response_model.model_validate(value).model_dump(exclude_none=True), None
    except ValidationError as error:
        errors=error.errors()
        if (not errors or any(row['type']!='literal_error' or len(row['loc'])!=3
                or row['loc'][0]!='findings' or type(row['loc'][1]) is not int
                or row['loc'][2]!='severity' for row in errors)):
            raise
        indexes=sorted({row['loc'][1] for row in errors})
    request={'invalid_findings':[{'finding_index':index,'finding':deepcopy(value['findings'][index])}
                                  for index in indexes],
             'policy':'保留全部发现及原覆盖声明；仅为这些非法枚举给出显式模型分类，不补写事实或人工批准。'}
    returned, run_id=repair(request)
    corrections=SeverityCorrections.model_validate(returned).model_dump()['severities']
    observed=[row['finding_index'] for row in corrections]
    if len(observed)!=len(set(observed)) or set(observed)!=set(indexes):
        raise ValueError('严重程度修复须逐一且仅一次对应全部非法字段')
    revised=deepcopy(value)
    for row in corrections:revised['findings'][row['finding_index']]['severity']=row['severity']
    parsed=response_model.model_validate(revised).model_dump(exclude_none=True)
    receipt={'method':'bounded_model_severity_enum_repair','run_id':run_id,
        'original_values':{str(index):deepcopy(value['findings'][index]['severity']) for index in indexes},
        'corrections':corrections,'findings_text_unchanged':True,'coverage_unchanged':True,
        'human_approval':False}
    return parsed,receipt


def coverage_with_severity_repair(value, expected, repair):
    """Retain exact read receipts and permit only explicit severity classification."""
    probe=deepcopy(value)
    if isinstance(probe,dict):probe['findings']=[]
    # Fail before any paid classification if identities or coverage are invalid.
    validate_receipts(probe,expected)
    parsed,receipt=verification_with_severity_repair(value,repair,response_model=CoverageResponse)
    return validate_receipts(parsed,expected),receipt
