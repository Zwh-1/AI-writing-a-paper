"""Bounded whole-paper review: read leaf text, navigate indexes, verify original passages."""
from copy import deepcopy
from pydantic import Field
from pydantic import ValidationError
from .. import db,documents,security,provider
from ..source_payload import token_upper_bound
from .common import state,owned,digest,fail
from .models import Strict,Verification
from . import profiles,provider_adapter,prompts,sentences,verification,evidence
from .provenance import revision_permissions
from . import review_response


# Severity buckets used by the whole-paper gate.  Only `blocker` findings must
# be resolved before a candidate can be written as a draft; `warning` and
# `info` remain author-confirmation or general advice and do not stop writing.
def bucket(severity):
    return {'blocker': 'hard_blocker', 'warning': 'needs_author', 'info': 'advice'}.get(str(severity or '').lower(), 'advice')


def classify(findings):
    """Bucket findings by their consequences for the whole-paper write gate."""
    buckets = {'hard_blocker': [], 'needs_author': [], 'advice': []}
    for finding in findings or []:
        key = bucket(finding.get('severity'))
        buckets[key].append(finding)
    return buckets


def chapter_finding_locations(parsed,sid,node_ids):
    """Keep chapter-wide findings at the provided chapter, never invent a paragraph."""
    parsed=deepcopy(parsed)
    for finding in parsed.get('findings',[]):
        nid=finding.get('node_id')
        if nid==sid and nid not in node_ids:
            finding['node_id']=''
            finding['location_resolution']={'method':'provided_section_identity','original_node_id':nid,
                                            'paragraph_location':'not_provided','semantic_verdict':'unchanged'}
        elif nid and nid not in node_ids:
            fail('INVALID_FINDING','章内核验指向范围外段落')
        finding['section_ids']=[sid]
    return parsed


def cross_finding_locations(parsed,by_node,versions):
    """Resolve only identities actually supplied in this original-text review."""
    parsed=deepcopy(parsed)
    for finding in parsed.get('findings',[]):
        nid=finding.get('node_id')
        if nid in by_node:finding['section_ids']=[by_node[nid]['section_id']]
        elif nid in versions:
            finding['node_id']='';finding['section_ids']=[nid]
            finding['location_resolution']={'method':'provided_section_identity','original_node_id':nid,
                'paragraph_location':'not_provided','semantic_verdict':'unchanged'}
        elif nid:fail('INVALID_FINDING','跨章核验指向未提供的段落或章节')
    return parsed


def merge_read_scopes(first,second):
    """Union actual read observations, retaining separate receipts and gaps."""
    if not isinstance(first,dict) or not isinstance(second,dict):
        raise ValueError('阅读范围必须保留原始结构')
    if not first.get('parse_id') or first.get('parse_id')!=second.get('parse_id'):
        raise ValueError('原文解析版本不同')
    allowed={'question_bound_reading_range','disjoint_read_observations'}
    if first.get('scope') not in allowed or second.get('scope') not in allowed:
        raise ValueError('不能推断未知类型的阅读覆盖')
    variable={'scope','passage_ids','reading_ranges'}
    if {k:v for k,v in first.items() if k not in variable}!={k:v for k,v in second.items() if k not in variable}:
        raise ValueError('阅读范围的版本元数据不同')
    for value in (first,second):
        passages=value.get('passage_ids');ranges=value.get('reading_ranges')
        if (not isinstance(passages,list) or not passages or
                any(not isinstance(p,str) or not p for p in passages) or
                not isinstance(ranges,list) or not ranges):
            raise ValueError('缺少明确的已读范围')
        for row in ranges:
            if (not isinstance(row,dict) or set(row)-{'unit_id','char_start','char_end','reading_id'}
                    or row.get('unit_id') not in passages
                    or type(row.get('char_start')) is not int or type(row.get('char_end')) is not int
                    or not 0<=row['char_start']<row['char_end']
                    or row.get('reading_id') is not None and
                       (not isinstance(row['reading_id'],str) or not row['reading_id'])):
                raise ValueError('已读范围或阅读记录无效')
    merged=deepcopy(first)
    merged['passage_ids']=list(dict.fromkeys([*first['passage_ids'],*second['passage_ids']]))
    merged['reading_ranges']=deepcopy(first['reading_ranges'])
    for row in second['reading_ranges']:
        if row not in merged['reading_ranges']:merged['reading_ranges'].append(deepcopy(row))
    merged['scope']='disjoint_read_observations'
    return merged


def merge_candidate_provenance(previous,manifest):
    """Reading sessions may differ; immutable content versions may not."""
    merged=deepcopy(previous)
    for field in ('knowledge_unit_versions','knowledge_read_scopes','document_reading_versions','fact_revisions','source_read_scopes'):
        target=merged.setdefault(field,{})
        for identity,value in manifest.get(field,{}).items():
            if identity in target and target[identity]!=value:
                if field!='knowledge_read_scopes':
                    fail('INPUT_VERSION_CHANGED','全文候选使用了不同版本的依据',409)
                try:value=merge_read_scopes(target[identity],value)
                except ValueError as error:
                    fail('INPUT_VERSION_CHANGED','全文候选的原文阅读范围不兼容：'+str(error),409)
            target[identity]=deepcopy(value)
    for field in ('source_ids','file_ids'):
        merged[field]=list(dict.fromkeys([*merged.get(field,[]),*manifest.get(field,[])]))
    return merged


def review_rule_context(package,section,candidate=None):
    """Use the same published scope/conditions as the source writing operation."""
    from .. import rules as rule_service
    candidate=candidate or {};meta=candidate.get('manifest') or {};spec=meta.get('task_spec') or {}
    operation=spec.get('operation') or ('translate' if section['kind']=='abstract_en'
        else 'revise' if meta.get('paper_revision_source') else 'generate')
    keys=('id','statement','scope','operations','value','modality','conditions','applies_to')
    return [{key:row[key] for key in keys if key in row}
            for row in rule_service.applicable(package,section,operation,stage='review')
            if row['category']!='format' and row['modality'] in ('mandatory','recommended')]


def review_blocks(document):
    """Keep native objects and their real bindings in the text review input.

    Figure metadata accompanies an existing body block, so text coverage and
    successful unrelated chunk identities remain stable. A figure-only document
    still produces its own review unit. This structural view is not visual QA.
    """
    def inline(node):
        if node['type']=='text':return node.get('text','')
        if node['type']=='citation':return '[原生文献引用:'+node.get('attrs',{}).get('citationId','')+']'
        if node['type']=='crossReference':return '[原生图表引用:'+node.get('attrs',{}).get('targetId','')+']'
        if not node.get('content'):return documents.plain(node)
        return ''.join(inline(child) for child in node.get('content',[]))
    def visit(node):
        if node['type']=='table':
            rows=[[documents.plain(cell) for cell in row.get('content',[])] for row in node.get('content',[])]
            yield node,'原生表格结构上下文（结构标签不属于正文，caption为实际表题）\n'+db.dumps({'caption':node.get('attrs',{}).get('caption',''),'note':node.get('attrs',{}).get('note',''),'rows':rows}),'table'
            return
        if node['type'] in ('paragraph','heading'):
            yield node,inline(node),node['type']
            return
        for child in node.get('content',[]):yield from visit(child)
    blocks=list(visit(document));all_nodes=list(documents.nodes(document))
    by_id={n.get('attrs',{}).get('nodeId'):n for n in all_nodes if n.get('attrs',{}).get('nodeId')}
    positions={id(n):i for i,n in enumerate(all_nodes)}
    block_by_id={n.get('attrs',{}).get('nodeId'):i for i,(n,_,_) in enumerate(blocks)}
    contexts={}
    for figure in (n for n in all_nodes if n['type'] in ('figure','table')):
        attrs=figure.get('attrs',{});fid=attrs.get('nodeId');eid=attrs.get('explanationNodeId')
        explanation=by_id.get(eid);ea=(explanation or {}).get('attrs',{})
        reverse=[n for n in all_nodes if n.get('attrs',{}).get('describesFigureId')==fid and fid]
        target=block_by_id.get(eid)
        if target is None:
            target=next((block_by_id[n['attrs']['nodeId']] for n in reverse if n.get('attrs',{}).get('nodeId') in block_by_id),None)
        if target is None:
            target=next((i for i,(n,_,_) in enumerate(blocks) if positions[id(n)]>positions[id(figure)]),len(blocks)-1 if blocks else None)
        meta={'native_'+figure['type']:{k:attrs[k] for k in ('nodeId','caption','note','artifactId','assetVersionId','svgSha256','diagramType','figurePurpose','evidenceIds') if k in attrs},
            'document_order':positions[id(figure)],
            'explanation_binding':{'declared_node_id':eid,'node_exists':explanation is not None,
                'node_type':(explanation or {}).get('type'),'describes_figure_id':ea.get('describesFigureId'),
                'occurs_after_figure':positions[id(explanation)]>positions[id(figure)] if explanation is not None else None,
                'reverse_bound_node_ids':[n.get('attrs',{}).get('nodeId') for n in reverse]},
            'scope':'当前候选的真实结构元数据；图表标题和绑定不是正文，未在此执行图像视觉核验，也不证明系统运行或测试结果。'}
        if target is None:
            target=len(blocks);blocks.append((figure,'',figure['type']))
        contexts.setdefault(target,[]).append(meta)
    for i,(node,text,kind) in enumerate(blocks):
        described=node.get('attrs',{}).get('describesFigureId')
        if described:
            linked=by_id.get(described)
            contexts.setdefault(i,[]).append({'native_explanation':{'node_id':node.get('attrs',{}).get('nodeId'),
                'declared_describesFigureId':described,'target_type':(linked or {}).get('type'),'target_present':bool(linked and linked['type'] in ('figure','table'))}})
        if i in contexts:
            blocks[i]=(node,text+'\n[原生图与说明结构上下文]'+db.dumps(contexts[i]),kind)
    return blocks

class RequestPassages(Strict):
    node_ids:list[str]=Field(min_length=1,max_length=12)
    question:str=Field(min_length=1,max_length=2000)
class Navigation(Verification):
    requests:list[RequestPassages]=Field(default_factory=list,max_length=16)

NAV=prompts.BOUNDARY+'''跨章导航：以下摘要仅供找问题，不能当作原文证据。选出需要跨章节对照的实际段落ID和问题，后续会读取原文。返回 {"requests":[{"node_ids":["给定段落ID"],"question":"需核对的关系"}],"findings":[],"coverage_complete":true,"summary":"检查的索引范围和限制"}。不要直接根据摘要宣布事实成立或矛盾已证明。'''
NAV+=' 每个请求最多12个实际段落ID，总共最多16个请求。范围过大时按明确的小问题分别提出请求，不能截断段落清单或把未覆盖关系写成已经核验。'


def navigation_result(call, payload):
    """Repair only a returned navigation contract; uncertain calls are not retried."""
    returned = call(NAV, payload, 'paper_navigation', {})
    try:
        return Navigation.model_validate(returned).model_dump()
    except ValidationError as error:
        repaired = call(NAV, {**payload, 'format_repair': {
            'returned_result': returned, 'validation_error': str(error),
            'policy': '仅修复已返回导航的JSON契约；每请求最多12段，总共最多16请求。'
                      '保留原问题、实际段落编号与未覆盖关系。拆分须给出具体小问题，'
                      '不能丢弃范围、扩大证据或将未核验关系标为成立。'}},
                        'paper_navigation', {'format_attempt': 1})
        return Navigation.model_validate(repaired).model_dump()

def review(task,body,candidate_sections=None,on_progress=None):
    """Review either saved sections or an explicit whole-paper candidate.

    ``candidate_sections`` is a list of ``{section_id, document, title, text}``
    items produced by ``paper_writing.run``.  When provided, the review reads
    those in-memory documents instead of the currently saved revisions, so a
    not-yet-adopted candidate can be checked before it is written.  All version
    and permission guards still run against the frozen inputs of the candidate.
    """
    from .paper_review import coverage,candidate_coverage
    from ..ai_runtime.receipts import unresolved
    # Chapter slots permit independent work in this attempt, never recovery
    # around an unacknowledged request left by an earlier execution.
    unresolved(task)
    pid=task['project_id'];head=state(pid);profile=profiles.get(pid,body['profile_id']);_,cfg,_=profiles.for_session(pid,profile['id']);scope=candidate_coverage(pid,candidate_sections) if candidate_sections is not None else coverage(pid)
    from ..paper_delivery_policy import effective_config
    cfg=effective_config(task,cfg,review=True)
    p=security.require_project(pid);package=db.one('SELECT * FROM rule_packages WHERE id=?',(p['rule_package_id'],))
    if not package:fail('RULE_PACKAGE_REQUIRED','请先发布论文规则包')
    rules=[r for r in db.loads(package['rules'],[]) if r['category']!='format' and r['modality'] in ('mandatory','recommended')]
    for rule in rules:
        if rule.get('source_id'):
            original=db.one('SELECT file_id FROM sources WHERE id=?',(rule['source_id'],))
            if not original or not security.file_allows_remote(original['file_id'],pid):fail('SOURCE_ACCESS_REVOKED','全文规则来源禁止外发',403)
    # When a candidate is supplied, use its in-memory documents and frozen
    # manifests.  Otherwise fall back to the currently saved revisions.
    candidate = {row['section_id']: row for row in (candidate_sections or [])
                 if isinstance(row, dict) and row.get('section_id')}
    selected=body.get('section_ids') or (list(candidate) if candidate else [s['section_id'] for s in scope['sections']]);versions={};by_node={};chapter_evidence={};chapter_nodes={};all_evidence={};chapter_contracts={};gaps=[];findings=[];summaries=[];chunk_records=[]
    provenance={};tracked_evidence={};cross_records=[];chapter_rules={};chapter_provenance={};chapter_tracked={}
    for sid in selected:
        s=db.one('SELECT * FROM sections WHERE id=? AND project_id=?',(sid,pid))
        if not s:fail('NOT_FOUND','章节不属于本项目',404)
        chapter_rules[sid]=review_rule_context(package,s,candidate.get(sid))
        from .contracts import require_remote_content
        contract_id=head['contracts'].get(sid);contract=db.loads(owned('contract',contract_id,pid)['content_json'],{}) if contract_id else {}
        require_remote_content(pid,contract);chapter_contracts[sid]={'version_id':contract_id,'content':contract}
        if sid in candidate:
            row=candidate[sid]
            document=row.get('document') or {}
            if not document:gaps.append({'section_id':sid,'reason':'no_text'});continue
            rid=row.get('revision_id') or ('candidate:'+digest(document)[:24])
            manifest=row.get('manifest') or {}
            # Only evidence_versions keys are real evidence-item ids.  fact_revisions
            # and source_ids reference facts and sources, which are not evidence
            # items, so they must not be passed to evidence.get.
            ids=set(manifest.get('evidence_versions',{}).keys()) if isinstance(manifest.get('evidence_versions',{}),dict) else set()
            for eid in row.get('evidence_ids') or []:ids.add(eid)
            from ..writing_review_context import restore
            originals,restored=restore(pid,manifest)
            chapter_evidence[sid]=originals
            chapter_provenance[sid]=merge_candidate_provenance({},manifest)
            chapter_provenance[sid]['fact_versions']={item['id']:item['revision'] for item in restored['facts']}
            chapter_tracked[sid]={e['id']:e for e in restored['project_evidence']}
            tracked_evidence.update({e['id']:e for e in restored['project_evidence']})
            provenance=merge_candidate_provenance(provenance,manifest)
            provenance.setdefault('fact_versions',{}).update(chapter_provenance[sid]['fact_versions'])
        else:
            r=documents.current(s)
            if not r:gaps.append({'section_id':sid,'reason':'no_text'});continue
            document=db.loads(r['document'],{});rid=r['id']
            revision_permissions(pid,r['id'])
            ids={d['upstream_id'] for d in db.rows("SELECT upstream_id FROM object_dependencies WHERE project_id=? AND downstream_type='revision' AND downstream_id=? AND upstream_type='evidence'",(pid,r['id']))}
        versions[sid]=rid;chapter_nodes[sid]=[]
        for node,text,unit_type in review_blocks(document):
            if not text.strip():continue
            nid=node['attrs']['nodeId'];passage={'node_id':nid,'section_id':sid,'section_title':s['title'],'revision_id':rid,'text':text,'unit_type':unit_type};by_node[nid]=passage;chapter_nodes[sid].append(passage)
        if sid not in candidate:
            chapter_evidence[sid]=[evidence.get(pid,eid,True) for eid in ids if eid]
            chapter_provenance[sid]={}
            chapter_tracked[sid]={e['id']:e for e in chapter_evidence[sid]}
            tracked_evidence.update({e['id']:e for e in chapter_evidence[sid]})
        all_evidence.update({e['id']:e for e in chapter_evidence[sid]})
    core=db.loads(owned('core',head['core_version_id'],pid)['content_json'],{}) if head['core_version_id'] else {}
    from .contracts import require_remote_content
    require_remote_content(pid,core)
    base={'thesis_core':core,'outline':[{'section_id':row['section_id'],'title':row['title']} for row in scope['sections']],
        'document_scope':'outline是本论文真实目录；证据文献内的目录属于他人文献。table是完整表块，内联原生引用标记由导出排版，不是正文残缺。',
        'rules':[{key:r[key] for key in ('id','statement','scope','operations','value','modality','conditions') if key in r} for r in rules]}
    candidate_scope=None
    if candidate:
        candidate_scope={'status':'complete_unadopted_candidate' if set(selected)<=set(versions) else 'partial_candidate',
            'current_body_field':'passages','sections':list(versions),
            'source_boundary':'passages是本次待审的实际当前候选原文。evidence与合同中的旧候选、旧paper_context、旧阅读状态仅是来源历史，不能替代passages或据其断言当前候选未写。标题是目录导航，必须连同其后正文阅读。'}
    # Candidate sections are not yet saved revisions, so their pseudo ids must
    # not enter `related_revisions` — `check_manifest` compares those against
    # the live sections and would reject an un-adopted candidate.  The report
    # keeps the reviewed candidate ids separately; only real saved revisions
    # participate in the provenance manifest.
    review_versions = {sid: rid for sid, rid in versions.items()}
    manifest_related = {}
    for sid, rid in versions.items():
        if isinstance(rid, str) and rid.startswith('candidate:'):
            continue
        manifest_related[sid] = rid
    manifest={**provenance,'project_id':pid,'stage':'paper_review','writing_task_id':task.get('id'),'paper_hash':body.get('paper_hash'),'profile_id':profile['id'],'profile_fingerprint':profile['route_fingerprint'],'project_state_revision':head['revision'],'core_version_id':head['core_version_id'],'target_snapshot_id':head['target_snapshot_id'],'rule_package_id':p['rule_package_id'],'related_revisions':manifest_related,'contract_versions':{sid:c['version_id'] for sid,c in chapter_contracts.items()},'evidence_versions':{e['id']:e['origin_version'] for e in tracked_evidence.values()},'permission_stamps':{eid:evidence.permission_stamp(pid,eid) for eid in tracked_evidence},'remote':True}
    chapter_manifests={sid:{**chapter_provenance[sid],'project_id':pid,'stage':'paper_chunk',
        'section_id':sid,'writing_task_id':task.get('id'),'profile_id':profile['id'],
        'profile_fingerprint':profile['route_fingerprint'],'core_version_id':head['core_version_id'],
        'target_snapshot_id':head['target_snapshot_id'],'rule_package_id':p['rule_package_id'],
        'project_snapshot_used':(candidate.get(sid,{}).get('manifest') or {}).get('project_snapshot_used',True),
        'related_revisions':{sid:manifest_related[sid]} if sid in manifest_related else {},
        'contract_version_id':chapter_contracts[sid]['version_id'],
        'contract_versions':{sid:chapter_contracts[sid]['version_id']},
        'evidence_versions':{eid:e['origin_version'] for eid,e in chapter_tracked[sid].items()},
        'permission_stamps':{eid:evidence.permission_stamp(pid,eid) for eid in chapter_tracked[sid]},'remote':True}
        for sid in chapter_nodes}
    from ..task_agents import freeze_shared_context
    frozen_collaboration=freeze_shared_context(task,'whole-paper-review:'+str(body.get('paper_hash') or digest(versions)))
    manifest.update(frozen_collaboration)
    for chapter_manifest in chapter_manifests.values():chapter_manifest.update(frozen_collaboration)
    review_run_ids=[]
    def report(complete=False):
        normalized=[]
        for finding in findings:
            value=deepcopy(finding);nid=value.get('node_id');sids=value.get('section_ids') or []
            if nid in by_node:sids=[by_node[nid]['section_id']]
            value.update(id=digest([body.get('paper_hash'),value])[:24],section_ids=sids or list(versions),
                         code=value.get('kind','coherence'),method='model_assisted',
                         suggested_action=value.get('suggested_revision') or value.get('rationale','对照原文修订后重新审查'))
            normalized.append(value)
        return {'findings':normalized,'coverage_complete':bool(complete and by_node and not gaps),'run_ids':list(dict.fromkeys(review_run_ids)),
                'summary':'按连续原文和已绑定来源检查章节，再定位跨章原文核对；未覆盖范围单列。',
                'reviewed_sections':versions,'coverage_report':scope,'chunks':chunk_records,
                'cross_passage_checks':cross_records,'unresolved_scopes':deepcopy(gaps),
                'navigation_summaries_are_evidence':False,'paper_hash':body.get('paper_hash'),
                'review_manifest':deepcopy(manifest),
                'coherence_coverage':{'complete':bool(complete and by_node and not gaps),'paragraphs_read':len({n for r in chunk_records for n in r['node_ids']}),'paragraphs_total':len(by_node),'review_units':'body_blocks_with_complete_tables_and_bound_figure_context'},
                'evidence_coverage':{'originals_provided':len(all_evidence),'versions_and_permissions_checked':True,
                    'joint_review_scopes':[deepcopy(r.get('source_scope',{'mode':'originals_and_complete_body'})) for r in cross_records if r.get('scope')=='full_current_candidate'],
                    'full_review_certifies_all_claims':False,'claim_checks':{sid:{
                        'coverage_complete':bool((row.get('writing_quality') or {}).get('semantic',{}).get('coverage_complete')),
                        'status':(row.get('writing_quality') or {}).get('semantic',{}).get('status','not_available')}
                        for sid,row in candidate.items()},'method':'prior_claim_checks_and_restored_originals_not_human_approval'}}
    def checkpoint():
        if on_progress:on_progress(report())
    def model_evidence(items):
        from .context import share_exact_code_text
        return share_exact_code_text([evidence.for_model(e) if 'origin_type' in e else deepcopy(e) for e in items])
    def fits(system,payload,request_manifest=None):
        from ..paper_review_wire import compact
        from ..paper_review_sources import prepared_input_estimate
        stage='paper_navigation' if system==NAV else 'paper_chunk'
        if payload.get('scope')=='全部当前候选原文的联合跨章核对':
            from .joint_review_scope import OUTPUT_NOTE
            system+='\n'+OUTPUT_NOTE
            stage='paper_cross_passages'
        # Preparation includes skill/delivery guidance, identifier aliases,
        # JSON/layout instructions and the provider measurement reserve.
        required=prepared_input_estimate(task,system,compact(payload),
            {**(request_manifest if request_manifest is not None else manifest),'stage':stage},cfg)
        return required+int(cfg['max_output_tokens'])<=int(cfg['context_limit'])
    def call_result(system,payload,stage,extra):
        from ..paper_review_wire import compact
        scoped=chapter_manifests.get(extra.get('section_id'),manifest) if stage in ('paper_chunk','paper_chunk_coverage','paper_chunk_severity_repair') else manifest
        if stage.startswith('paper_cross_'):
            # Cross-chapter output is a concise consistency report. Freeze the
            # bounded options in the request ledger without changing its route.
            extra={**extra,'request_options':{**scoped.get('request_options',{}),
                **{k:cfg[k] for k in ('thinking_enabled','reasoning_effort') if cfg.get(k) is not None},
                'max_output_tokens':min(8192,int(cfg['max_output_tokens'])),
                'context_limit':int(cfg['context_limit'])}}
        result=provider_adapter.call(task,profile,system,compact(payload),{**scoped,'stage':stage,**extra})
        parsed=review_response.parse(result['text'])
        return parsed,result.get('run_id')
    def call(system,payload,stage,extra):
        parsed,run_id=call_result(system,payload,stage,extra)
        if run_id:review_run_ids.append(run_id)
        return parsed
    def review_passages(payload,stage,extra):
        system=prompts.COHERENCE
        if stage=='paper_cross_passages' and payload.get('scope')=='全部当前候选原文的联合跨章核对':
            from .joint_review_scope import OUTPUT_NOTE
            system+='\n'+OUTPUT_NOTE
        initial,run_id=call_result(system,payload,stage,extra)
        run_ids=[run_id] if run_id else []
        parsed,severity_repair=review_response.verification_with_severity_repair(initial,
            lambda request:call_result(review_response.SEVERITY_REPAIR_NOTE,
                {'format_repair':request},stage+'_severity_repair',
                {**extra,'severity_repair_for':run_id}))
        if severity_repair and severity_repair.get('run_id'):run_ids.append(severity_repair['run_id'])
        declaration=('not_reported' if 'coverage_complete' not in initial else
                     'reported_true' if initial['coverage_complete'] else 'reported_false')
        receipt={'initial_run_id':run_id,'declaration':declaration}
        for note_field in review_response.AUXILIARY_NOTE_FIELDS:
            if parsed.get(note_field) is not None:receipt[note_field]=parsed[note_field]
        if severity_repair:receipt['severity_repair']=severity_repair
        if declaration=='not_reported':
            follow_stage='paper_chunk_coverage' if stage=='paper_chunk' else 'paper_cross_coverage'
            batches=review_response.coverage_batches(task,run_id,payload['passages'],cfg)
            results=[]
            for batch_index,passages in enumerate(batches):
                metadata={**extra,'coverage_followup_for':receipt['initial_run_id']}
                if len(batches)>1:metadata['coverage_batch_index']=batch_index
                raw,follow_run_id=call_result(prompts.BOUNDARY+review_response.coverage_note(stage,len(passages)),
                    {**payload,'passages':passages,'prior_review':initial,'coverage_requirement':'逐一实际补审全部passages；原findings完整保留'},
                    follow_stage,metadata)
                follow,follow_severity_repair=review_response.coverage_with_severity_repair(raw,
                    {p['node_id'] for p in passages},
                    lambda request:call_result(review_response.SEVERITY_REPAIR_NOTE,
                        {'format_repair':request},follow_stage+'_severity_repair',
                        {**metadata,'severity_repair_for':follow_run_id}))
                if follow_run_id:run_ids.append(follow_run_id)
                if follow_severity_repair and follow_severity_repair.get('run_id'):
                    run_ids.append(follow_severity_repair['run_id'])
                if follow_severity_repair:
                    receipt.setdefault('followup_severity_repairs',[]).append({
                        'coverage_run_id':follow_run_id,'batch_index':batch_index,**deepcopy(follow_severity_repair)})
                results.append({'run_id':follow_run_id,**deepcopy(follow)})
            follow=results[0] if len(results)==1 else {
                'run_id':None,'batches':results,'run_ids':[row['run_id'] for row in results if row['run_id']],
                'receipts':[item for row in results for item in row['receipts']],
                'findings':[item for row in results for item in row['findings']],
                'coverage_complete':all(row['coverage_complete'] for row in results),
                'summary':'已按冻结批次逐一核对本范围，完整判断与说明保留在batches。'}
            receipt['followup']=deepcopy(follow)
            parsed['findings'].extend(follow['findings'])
            parsed['coverage_complete']=follow['coverage_complete']
            parsed['summary']=parsed['summary'] or follow['summary']
        return parsed,receipt,run_ids
    # Each chapter's original evidence is immutable within this review. Build
    # its model representation once instead of rebuilding it for every fit test.
    chapter_payloads={sid:{**base,'rules':chapter_rules[sid],
        'scope':'连续原文单元；不能从摘要推断事实；仅按本章实际适用的规则及其局部对象/强弱核对，不扩大范围',
        'contract':chapter_contracts[sid],'evidence':model_evidence(chapter_evidence[sid])}
        for sid in chapter_nodes}
    def chunk(sid,passages):
        return {**chapter_payloads[sid],'passages':passages}
    source_batch_cache={}
    def source_batches(sid,passages):
        from ..paper_review_sources import batches
        key=(sid,tuple(p['node_id'] for p in passages))
        if key not in source_batch_cache:
            source_batch_cache[key]=batches(chunk(sid,passages),lambda value:fits(prompts.COHERENCE,value,chapter_manifests[sid]))
        return source_batch_cache[key]
    # Older paid requests used one task-wide stage slot. Keep that identity on
    # recovery so adding chapter slots cannot bypass unknowns or lose replay.
    legacy_slots=any(not db.loads(row['manifest'],{}).get('section_id') for row in db.rows(
        "SELECT manifest FROM generation_runs WHERE task_id=? AND json_extract(manifest,'$.stage') IN ('paper_chunk','paper_chunk_coverage')",
        (task['id'],)))
    def review_chunk(sid,passages,index):
        from . import paper_review_reuse as reuse
        scope_id=digest([versions[sid],[x['node_id'] for x in passages]])
        extra={'scope_id':scope_id}
        if not legacy_slots:extra.update(section_id=sid,paper_chunk_index=index)
        if length_recoveries.get(sid):
            extra.update(review_length_recovery_policy=review_length_recovery.POLICY,
                review_length_recovery_run_ids=[r['run_id'] for r in length_recoveries[sid]],
                review_recovery_passage_count=len(passages),review_recovery_original_count=len(chapter_nodes[sid]))
            extra['request_options']={**chapter_manifests[sid].get('request_options',{}),
                **{k:cfg[k] for k in ('thinking_enabled','reasoning_effort') if cfg.get(k) is not None},'max_output_tokens':int(cfg['max_output_tokens']),
                'context_limit':int(cfg['context_limit'])}

        payloads=source_batches(sid,passages)
        if not payloads:fail('CONTEXT_BUDGET_EXCEEDED','章节原文和必要来源无法完整分批审查')
        payload=payloads[0] if len(payloads)==1 else {'lossless_source_batches':payloads}
        local_manifest={**chapter_manifests[sid],**extra}
        input_key=reuse.key(task,profile,prompts.COHERENCE,payload,local_manifest)
        from ..ai_runtime.policy import payload as task_payload
        force_review=body.get('force_review') is True or task_payload(task).get('force_review') is True
        cached=None if force_review else reuse.load(task,input_key,local_manifest)
        if cached:return cached
        if len(payloads)==1:
            parsed,receipt,run_ids=review_passages(payloads[0],'paper_chunk',extra)
        else:
            results=[];run_ids=[];batch_receipts=[]
            for index,value in enumerate(payloads):
                batch_scope=digest([scope_id,'source_batch',index,value])
                batch_extra={**extra,'scope_id':batch_scope,'source_batch_index':index}
                parsed_part,receipt_part,ids=review_passages(value,'paper_chunk',batch_extra)
                results.append(parsed_part);run_ids.extend(ids)
                batch_receipts.append({'scope_id':batch_scope,'coverage_receipt':receipt_part})
            unique={digest(f):f for row in results for f in row['findings']}
            parsed={'findings':list(unique.values()),'coverage_complete':all(row['coverage_complete'] for row in results),
                    'summary':'全部正文与原始来源分批核对；每批的原始回执保留在source_batches。'}
            receipt={'declaration':'source_batches','batches':batch_receipts,
                     'source_batch_count':len(payloads),'originals_truncated':False}
        node_ids=list(dict.fromkeys(x['node_id'] for x in passages))
        parsed=chapter_finding_locations(parsed,sid,node_ids)
        record={'scope_id':scope_id,'section_id':sid,'revision_id':versions[sid],'node_ids':node_ids,'coverage_complete':parsed['coverage_complete'],'coverage_receipt':receipt}
        reuse.save(task,input_key,local_manifest,record,parsed)
        missing=[] if parsed['coverage_complete'] else [{'scope_id':scope_id,'reason':'model_reported_incomplete' if receipt['declaration']=='reported_false' else 'coverage_followup_incomplete'}]
        return {'record':record,'parsed':parsed,'gaps':missing,'run_ids':run_ids}
    from .. import review_length_recovery
    length_recoveries={sid:review_length_recovery.confirmed(task,sid) for sid in chapter_nodes}
    planned={};ordinal=0
    for sid,passages in chapter_nodes.items():
        # Recreate exact parent splits, then split only acknowledged failed
        # children. Completed siblings retain their payload and reuse key.
        groups,unresolved=review_length_recovery.plan_groups(passages,
            lambda values:source_batches(sid,values),versions[sid],length_recoveries[sid],
            recover_changed_scope=bool(length_recoveries[sid]))
        gaps.extend({'node_id':passage['node_id'],'section_id':sid,
            'reason':'indivisible_passage_or_required_evidence_exceeds_budget'} for passage in unresolved)
        planned[sid]=[(ordinal+index,sid,group,index) for index,group in enumerate(groups)]
        ordinal+=len(groups)
    planning_gaps=deepcopy(gaps);completed_chunks={}
    def merge_chunk(index,result):
        # Only the calling thread publishes progress. Completion order does not
        # change findings, scope order, or which coverage receipt belongs to a block.
        completed_chunks[index]=result
        ordered=[completed_chunks[key] for key in sorted(completed_chunks)]
        chunk_records[:]=[row['record'] for row in ordered]
        summaries[:]=[{**{name:value for name,value in row['record'].items() if name!='reuse'},
            'summary':row['parsed']['summary']} for row in ordered]
        findings[:]=[finding for row in ordered for finding in row['parsed']['findings']]
        gaps[:]=[*planning_gaps,*[gap for row in ordered for gap in row['gaps']]]
        review_run_ids[:]=[identity for row in ordered for identity in row['run_ids']]
        checkpoint()
    from ..ai_runtime.parallel import run as parallel
    # Keep chapter order and request identities, while refilling free workers
    # as soon as an independent chapter finishes a block. No global wave barrier.
    current=[queue[position] for position in range(max((len(queue) for queue in planned.values()),default=0))
             for queue in planned.values() if position<len(queue)]
    operations={index:(lambda sid=sid,group=group,position=position:review_chunk(sid,group,position))
                for index,sid,group,position in current}
    if legacy_slots:
        for index,operation in operations.items():merge_chunk(index,operation())
    else:
        parallel(task,operations,on_result=merge_chunk,
                 serial_keys={index:sid for index,sid,group,position in current})
    def review_cross(payload,extra):
        from . import paper_review_reuse as reuse
        from ..ai_runtime.policy import payload as task_payload
        local_manifest={**manifest,**extra,'stage':'paper_cross_passages'}
        system=prompts.COHERENCE
        if payload.get('scope')=='全部当前候选原文的联合跨章核对':
            from .joint_review_scope import OUTPUT_NOTE
            system+='\n'+OUTPUT_NOTE
        input_key=reuse.key(task,profile,system,payload,local_manifest)
        force=body.get('force_review') is True or task_payload(task).get('force_review') is True
        cached=None if force else reuse.load(task,input_key,local_manifest,review_stage='paper_cross_passages')
        if cached:
            return cached['parsed'],cached['record']['coverage_receipt'],cached['run_ids'],cached['record']['reuse']
        parsed,receipt,run_ids=review_passages(payload,'paper_cross_passages',extra)
        record={'scope_id':extra.get('scope_id'),'section_id':None,'revision_id':digest(versions),
            'node_ids':[row['node_id'] for row in payload.get('passages',[])],
            'coverage_complete':parsed['coverage_complete'],'coverage_receipt':receipt,
            'review_stage':'paper_cross_passages'}
        reuse.save(task,input_key,local_manifest,record,parsed)
        return parsed,receipt,run_ids,None
    # A complete original-text cross review is preferable when it fits the
    # configured context. Navigation is only needed for larger manuscripts.
    from .joint_review_scope import select as select_joint
    joint_payload=select_joint(base,list(by_node.values()),
        [{'section_id':sid,**value} for sid,value in chapter_contracts.items()],
        model_evidence(list(all_evidence.values())),candidate_scope,lambda value:fits(prompts.COHERENCE,value))
    joint=bool(by_node and len(versions)>1 and joint_payload is not None)
    if joint:
        joint_question=joint_payload['question']
        parsed,receipt,run_ids,reused=review_cross(joint_payload,{'review_scope':'full_current_candidate'})
        review_run_ids.extend(run_ids)
        parsed=cross_finding_locations(parsed,by_node,versions)
        findings.extend(parsed['findings'])
        cross_records.append({'scope':'full_current_candidate','request':{'question':joint_question,'node_ids':list(by_node)},
                              'result':parsed,'coverage_receipt':receipt,
                              'source_scope':deepcopy(joint_payload.get('source_scope',{'mode':'originals_and_complete_body'})),
                               **({'reuse':reused} if reused else {})})
        if not parsed['coverage_complete']:gaps.append({'reason':'cross_passages_incomplete','scope':'full_current_candidate'})
        checkpoint()
    groups=[];current=[]
    for summary in ([] if joint else summaries):
        payload={**base,'navigation_indexes':[*current,summary]}
        if fits(NAV,payload):current.append(summary)
        else:
            if current:groups.append(current);current=[]
            if fits(NAV,{**base,'navigation_indexes':[summary]}):current=[summary]
            else:gaps.append({'scope_id':summary['scope_id'],'reason':'navigation_index_exceeds_budget'})
    if current:groups.append(current)
    if len(groups)>1:gaps.append({'reason':'cross_navigation_groups_not_jointly_reviewed','groups':len(groups),'action':'需要更具体的全文问题或人工跨组复核'})
    for indexes in groups:
        nav=navigation_result(call,{**base,'navigation_indexes':indexes})
        if nav['findings']:gaps.append({'reason':'navigation_findings_require_original_passages'})
        if not nav['coverage_complete']:gaps.append({'reason':'navigation_incomplete'})
        for request in nav['requests']:
            if set(request['node_ids'])-set(by_node):gaps.append({'reason':'navigation_unknown_node','request':request});continue
            passages=[by_node[nid] for nid in dict.fromkeys(request['node_ids'])];ids={e['id'] for passage in passages for e in chapter_evidence[passage['section_id']]}
            payload={**base,'question':request['question'],'passages':passages,'contracts':[{'section_id':sid,**chapter_contracts[sid]} for sid in dict.fromkeys(passage['section_id'] for passage in passages)],'evidence':model_evidence([all_evidence[eid] for eid in ids])}
            if not fits(prompts.COHERENCE,payload):gaps.append({'reason':'cross_original_passages_exceed_budget','request':request});continue
            result,receipt,run_ids,reused=review_cross(payload,{})
            review_run_ids.extend(run_ids)
            result=cross_finding_locations(result,by_node,versions)
            findings.extend(result['findings']);cross_records.append({'request':request,'result':result,'coverage_receipt':receipt,**({'reuse':reused} if reused else {})})
            if not result['coverage_complete']:gaps.append({'reason':'cross_passages_incomplete','request':request})
            checkpoint()
    covered={nid for chunk in chunk_records for nid in chunk['node_ids']}
    for nid in set(by_node)-covered:gaps.append({'node_id':nid,'reason':'not_read'})
    result=report(True)
    identity=verification.save_run(pid,None,'paper_review',manifest,result,'model_assisted','completed')
    return {'verification_run_id':identity,**result}
