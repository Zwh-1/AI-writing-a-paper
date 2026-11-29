"""Chapter intent selects source requirements; presence never grants support."""
import re
from copy import deepcopy
from pathlib import PurePosixPath

VERSION = 'section.evidence.policy.v1'
ALIASES = {'literature_review': 'literature', 'related_work': 'literature',
           'abstract_en': 'abstract', 'design': 'system_design', 'testing': 'results',
           'implementation_details': 'implementation'}
TECHNICAL = {'requirements', 'system_design', 'implementation', 'results'}
DOCUMENT_ORIGINS = {'source', 'knowledge_unit', 'document_reading'}


def kind(section):
    value = section.get('kind', 'body')
    return ALIASES.get(value, value)


def resolve(section, contract=None, *, operation='generate'):
    chapter = kind(section)
    contract = contract or {}
    required = []
    if chapter == 'literature':
        preferred = ['literature', 'material_observation']
        intent = 'literature'
        required = [{'id': 'literature_basis', 'source_types': ['research_original'],
                     'claim_type': 'literature', 'description': '可定位且获准用于研究的文献或资料原文'}]
    elif chapter == 'implementation':
        preferred = ['code_observation', 'test_definition']
        intent = 'implementation'
        required = [{'id': 'implementation_basis', 'source_types': ['code'],
                     'claim_type': 'implementation', 'description': '当前基线中实际读取的实现源码'}]
    elif chapter == 'results':
        preferred = ['test_run', 'data_result', 'test_definition']
        intent = 'results'
    elif chapter in {'requirements', 'system_design'}:
        preferred = ['material_observation', 'code_observation', 'author_statement']
        intent = 'project'
    else:
        preferred = ['material_observation', 'literature', 'code_observation']
        intent = 'synthesis' if chapter in {'abstract', 'conclusion'} else 'project'
    declared = contract.get('required_claims', [])
    for index, claim in enumerate(declared if isinstance(declared, list) else []):
        if not isinstance(claim, dict):
            continue
        typ = claim.get('claim_type', claim.get('type'))
        if typ in {'implementation', 'execution', 'literature'}:
            required.append({'id': str(claim.get('id', 'claim_' + str(index))),
                'claim_type': typ, 'description': str(claim.get('statement', typ)),
                'source_types': [{'implementation': 'code', 'execution': 'execution_record',
                                  'literature': 'research_original'}[typ]]})
    if operation in {'translate', 'polish'}:
        required = []
    return {'schema': VERSION, 'chapter_kind': chapter, 'intent': intent,
            'operation': operation, 'required_claims': required, 'preferred_kinds': preferred,
            'code_required': any('code' in row['source_types'] for row in required),
            'missing_evidence_action': 'limit_claims_or_request_material',
            'disallowed_substitutions': ['代码不证明文献观点', '文献不证明本项目已经实现',
                '测试定义不证明执行通过', '配置不证明实际部署', '搜索预览和派生理解不替代原文'],
            'policy': '仅约束计划主张所需来源；存在证据不等于语义已核查或结果已验证。'}


def source_types(item, snapshot_id=None):
    payload = item.get('payload', {})
    origin = item.get('origin_type')
    typ = item.get('kind')
    if not origin and typ in {'code_observation','test_definition'} and payload.get('path') and payload.get('file_sha256'):
        origin='code'
    result = set()
    if origin in {'code','source','knowledge_unit'} and isinstance(payload.get('text'),str) and not payload['text'].strip():
        return {'empty_source'}
    if origin == 'code' and (not snapshot_id or item.get('origin_id', snapshot_id) == snapshot_id):
        path=payload.get('path','');extension=PurePosixPath(path).suffix.lower()
        from .project_grounding import categories
        if typ=='test_definition' or 'tests' in categories(path):result.add('test_definition')
        elif extension in {'.md','.txt','.rst'}:result.add('project_document')
        elif extension in {'.json','.yaml','.yml','.toml'} or re.search(r'(?:^|/)(?:hardhat|vite|webpack|next)\.config\.',path):
            result.add('configuration')
        else:result.add('test_definition' if typ == 'test_definition' else 'code')
    if origin in DOCUMENT_ORIGINS:
        use = payload.get('material_use', {})
        role=payload.get('source_role')
        if origin=='source' and item.get('project_id'):
            from . import db
            original=db.one('SELECT f.* FROM files f JOIN sources s ON s.file_id=f.id WHERE s.id=? AND f.project_id=?',
                (item.get('origin_id'),item['project_id']))
            if original:
                from .material_policy import is_research,source_context
                use=source_context(original,'research' if is_research(original) else 'guidance');role=original['role']
        if (not use and typ=='literature') or (use.get('allowed_for_intent') and use.get('intent')=='research'):
            result.add('research_original')
        if typ!='guidance_observation' and (role in {'draft','data','supervisor'} or not use and typ!='literature'):
            result.add('project_document')
    if origin == 'author':
        result.add('author_statement')
    if origin=='artifact':result.add('project_artifact')
    if origin=='fact':result.add('project_fact')
    if origin == 'artifact' and typ in {'test_run', 'data_result', 'deployment'}:
        from .writing_evidence_quality import assess_result_evidence
        value=item
        if isinstance(payload.get('observed'),dict):
            value={**item,'payload':{'metadata':payload['observed'],
                'artifact_sha256':payload.get('original_artifact_sha256')}}
        assessment = assess_result_evidence(value)
        meta=value.get('payload',{}).get('metadata',{})
        if not isinstance(meta,dict):meta={}
        # The existing evidence assessor remains authoritative about execution.
        if assessment.get('can_assert_measurement') and (not snapshot_id or not meta.get('snapshot_id') or meta['snapshot_id']==snapshot_id):
            result.add('execution_record')
    return result


def assess(policy, items, *, snapshot_id=None, blocked=None):
    available = {}
    for item in items:
        if item.get('validity', 'current') not in {'current', 'historical'} or item.get('version_current') is False:
            continue
        for typ in source_types(item, snapshot_id):
            available.setdefault(typ, []).append(item['id'])
    return assess_available(policy, available, blocked=blocked)


def assess_available(policy, available, *, blocked=None):
    """Reassess cumulative source availability without rereading originals."""
    available = {typ: list(dict.fromkeys(ids)) for typ, ids in available.items()}
    requirements = []
    for claim in policy['required_claims']:
        ids = list(dict.fromkeys(identity for typ in claim['source_types'] for identity in available.get(typ, [])))
        requirements.append({**deepcopy(claim), 'evidence_ids': ids,
                             'status': 'source_available_not_semantically_verified' if ids else 'missing'})
    gaps = [{'code': 'EVIDENCE_INSUFFICIENT', 'question_id': row['id'],
             'required_sources': row['source_types'], 'reason': row['description'],
             'next_action': '补充或读取该主张的适用原文，或限定计划主张'}
            for row in requirements if not row['evidence_ids']]
    if policy['chapter_kind'] == 'results' and not available.get('execution_record'):
        gaps.append({'code': 'EXECUTION_RECORD_MISSING', 'question_id': 'execution_results',
                     'reason': '尚无足够等级的实际执行记录；可写测试方案，不可生成通过率、性能或部署效果结论',
                     'next_action': '补充本毕业设计的实际运行记录，或只保留测试定义与未核查状态'})
    status = 'blocked_access' if blocked else 'needs_material' if any(row['status'] == 'missing' for row in requirements) else 'ready_with_gaps' if gaps else 'ready'
    return {'schema': 'section.evidence.assessment.v1', 'status': status,
            'requirements': requirements, 'available_source_types': available, 'gaps': gaps,
            'blocker': blocked, 'semantic_support': 'not_granted', 'model_requests': 0}


def literature_originals(context, grounding, *, intent='project'):
    """Only server-read original research sources; guidance is never promoted."""
    result = []
    for item in context.get('project_evidence', []):
        allowed={'research_original'} if intent=='literature' else {'research_original','project_document'}
        if source_types(item, grounding.get('snapshot_id')) & allowed:
            use = item.get('payload', {}).get('material_use', {})
            if intent=='literature' and use and not use.get('allowed_for_intent', True):
                continue
            if item.get('kind') != 'guidance_observation':
                result.append(item)
    return result


def materialize_originals(pid,context):
    """Register only original research passages already selected by the server.

    The record is reconstructed from the owning source; supplied text is used
    solely to verify its exact scope, never accepted as evidence bytes.
    """
    from . import db
    from .writing_agent import evidence
    additions=[]
    for source in context.get('sources',[]):
        identity=source.get('id') or source.get('source_id')
        if not identity or not source.get('text'):continue
        row=db.one('SELECT s.text,f.id AS file_id,f.role,f.extension FROM sources s JOIN files f ON f.id=s.file_id '
                   'WHERE s.id=? AND f.project_id=?',(identity,pid))
        if not row:continue
        from .material_policy import is_research
        if not is_research({'id':row['file_id'],'role':row['role'],'extension':row['extension']}):continue
        text=source['text'];start=source.get('part_start',source.get('char_start'))
        if start is None:
            start=row['text'].find(text)
            if start<0 or row['text'].find(text,start+1)>=0:continue
        if type(start)is not int:continue
        end=start+len(text)
        if row['text'][start:end]!=text:continue
        locator={} if text==row['text'] else {'char_start':start,'char_end':end}
        prior=db.one("SELECT id FROM evidence_items WHERE project_id=? AND origin_type='source' AND origin_id=? "
            "AND kind='literature' AND locator_json=? AND validity='current' LIMIT 1",(pid,identity,db.dumps(locator)))
        item=evidence.get(pid,prior['id'],remote=True) if prior else evidence.create(pid,
            {'kind':'literature','origin_type':'source','origin_id':identity,'locator':locator})
        if not evidence.allowed_remote(pid,item['id']):
            from fastapi import HTTPException
            raise HTTPException(403,{'code':'SOURCE_ACCESS_REVOKED','message':'所选原文已禁止外发'})
        additions.append(item)
    for unit in context.get('knowledge_units',[]):
        if unit.get('material_use',{}).get('intent','research')!='research':continue
        from .writing_evidence_quality import resolve_unit_readings
        for passage in resolve_unit_readings(pid,unit,remote=True):
            locator={'start':passage['char_start'],'end':passage['char_end'],'before':0,'after':0,
                'max_chars':min(40000,max(200,passage['char_end']-passage['char_start'])),'intent':'research'}
            identity=passage['unit_id']
            prior=db.one("SELECT id FROM evidence_items WHERE project_id=? AND origin_type='knowledge_unit' AND origin_id=? "
                "AND kind='literature' AND locator_json=? AND validity='current' LIMIT 1",(pid,identity,db.dumps(locator)))
            additions.append(evidence.get(pid,prior['id'],remote=True) if prior else evidence.create(pid,
                {'kind':'literature','origin_type':'knowledge_unit','origin_id':identity,'locator':locator}))
    for value in context.get('document_readings',[]):
        identity=value.get('reading_id') or value.get('id')
        if not identity or value.get('intent')!='research':continue
        prior=db.one("SELECT id FROM evidence_items WHERE project_id=? AND origin_type='document_reading' AND origin_id=? "
            "AND validity='current' LIMIT 1",(pid,identity))
        additions.append(evidence.get(pid,prior['id'],remote=True) if prior else evidence.create(pid,
            {'kind':'literature','origin_type':'document_reading','origin_id':identity}))
    known={item['id'] for item in context.get('project_evidence',[])}
    for item in additions:
        if item['id'] in known:continue
        context.setdefault('project_evidence',[]).append({**evidence.for_model(item),
            'origin_type':item['origin_type'],'origin_id':item['origin_id'],'file_id':item['payload'].get('file_id')})
        known.add(item['id'])
    return additions


def validate_requirements(contract):
    from fastapi import HTTPException
    if 'required_claims' not in contract:return
    claims=contract['required_claims'];seen=set()
    if not isinstance(claims,list) or len(claims)>50:
        raise HTTPException(422,'必要主张必须为不超过50项的列表')
    for claim in claims:
        if (not isinstance(claim,dict) or claim.get('claim_type',claim.get('type')) not in {'literature','implementation','execution'} or
            not isinstance(claim.get('id'),str) or not 1<=len(claim['id'])<=80 or claim['id'] in seen or
            not isinstance(claim.get('statement'),str) or not 1<=len(claim['statement'])<=4000):
            raise HTTPException(422,'必要主张需要唯一编号、有效类型与明确表述')
        seen.add(claim['id'])


def claim_findings(paragraphs,context):
    """Reject a precise project-implementation assertion backed only by papers.

    General technical exposition and explicitly proposed/unverified work are
    left to the existing semantic review, rather than guessed from keywords.
    """
    from .writing_agent.sentences import ranges
    originals={item['id']:item for item in [*context.get('project_evidence',[]),*context.get('evidence',[])]}
    snapshot=(context.get('project_grounding') or {}).get('snapshot_id')
    result=[]
    for index,paragraph in enumerate(paragraphs):
        text=paragraph.get('text','')
        for start,end in ranges(text):
            sentence=text[start:end]
            if not re.search(r'(?:本系统|该系统|本项目|本平台).{0,20}(?:已实现|实现了|采用了|已完成|已支持)',sentence):continue
            if re.search(r'拟|计划|尚未|未核查|待验证|不能证明|不代表|未实现',sentence):continue
            identities=set(paragraph.get('evidence_ids',[]))
            for span in paragraph.get('claim_spans',[]):
                if span.get('text') and span['text'] in sentence:identities.update(span.get('evidence_ids',[]))
            selected=[originals[identity] for identity in identities if identity in originals]
            if not any('code' in source_types(item,snapshot) for item in selected):
                result.append({'kind':'project_claim_source_type','code':'project_claim_source_type','severity':'blocker',
                    'paragraph_index':index,'text':sentence,'start_cp':start,'end_cp':end,
                    'message':'本项目已经实现的具体主张缺少对应源码依据；文献、配置和作者意图不能替代实现原文。',
                    'repair_query':'补读该主张的当前项目实现并绑定具体范围，或据实际状态限定为设计/待实现。',
                    'method':'claim_source_type_check','semantic_support':'not_granted','requires_evidence':True})
    return result
