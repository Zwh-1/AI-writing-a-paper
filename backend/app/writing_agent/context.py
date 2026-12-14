from copy import deepcopy
from .. import db,security,documents,rules,knowledge_units
from ..knowledge_lineage import validation_scope
from .common import owned,state,section,blob,digest,fail
from . import evidence

@db.read_session()
@validation_scope(fresh=True)
def assemble(pid,sid,contract_id,profile,remote=True,evidence_ids=None,operation='generate',selection=None):
    p=security.require_project(pid);s=section(sid,pid);head=state(pid);contract=owned('contract',contract_id,pid);c=db.loads(contract['content_json'],{})
    if contract['section_id']!=sid:fail('INVALID_CONTRACT','任务不属于当前章节')
    if not head['core_version_id']:fail('PROJECT_NOT_READY','请先发布论文核心')
    core=owned('core',head['core_version_id'],pid);snapshot=owned('snapshot',head['target_snapshot_id'],pid) if head['target_snapshot_id'] else None;core_content=db.loads(core['content_json'],{})
    for cid in [*core_content.get('claim_versions',[]),*c.get('claim_versions',[])]:
        owned('claim',cid,pid)
        for link in db.rows('SELECT evidence_id FROM claim_evidence_links WHERE claim_version_id=?',(cid,)):
            if remote and not evidence.allowed_remote(pid,link['evidence_id']):fail('SOURCE_ACCESS_REVOKED','核心或任务引用了禁止外发的论断依据',403)
    from ..section_evidence_policy import resolve as evidence_policy
    chapter_policy=evidence_policy(s,c,operation=operation)
    code_optional_literature=chapter_policy['intent']=='literature' and not chapter_policy['code_required']
    if snapshot and snapshot['state']!='ready' and not code_optional_literature:fail('SNAPSHOT_UNSTABLE','当前来源快照不稳定')
    package=db.one('SELECT * FROM rule_packages WHERE id=? AND project_id=?',(p['rule_package_id'],pid))
    if not package:fail('RULE_PACKAGE_REQUIRED','请先发布论文规则包')
    rr=rules.applicable(package,s,operation);rr=[r for r in rr if r['category']!='format']
    if not rr:fail('RULE_PACKAGE_REQUIRED','当前章节没有适用内容规则')
    file_ids=set()
    for rule in rr:
        if rule.get('source_id'):
            source=db.one('SELECT file_id FROM sources WHERE id=?',(rule['source_id'],))
            if remote and (not source or not security.file_allows_remote(source['file_id'],pid)):fail('SOURCE_ACCESS_REVOKED','适用规则原件禁止外发',403)
            if source:file_ids.add(source['file_id'])
    intent_ids=[]
    for origin_id,content in ((core['id'],db.loads(core['content_json'],{})),(contract['id'],c)):
        text=db.dumps(content);version=digest(text);old=db.one("SELECT id FROM evidence_items WHERE project_id=? AND origin_type='author' AND origin_id=? AND origin_version=?",(pid,origin_id,version))
        item=evidence.get(pid,old['id']) if old else evidence.create(pid,{'kind':'author_statement','origin_type':'author','origin_id':origin_id,'text':text,'conditions':['仅代表用户发布的研究意图或章节任务','不能证明实现、执行、部署或效果']})
        intent_ids.append(item['id'])
    current=documents.current(s)
    fact_ids=list(dict.fromkeys([*core_content.get('fact_ids',[]),*c.get('fact_ids',[])]))
    artifact_ids=list(dict.fromkeys([*core_content.get('artifact_ids',[]),*c.get('artifact_ids',[])]))
    facts=[];fact_evidence_ids=[]
    if current and remote:
        from .provenance import revision_permissions
        revision_permissions(pid,current['id'])
    for fid in fact_ids:
        f=db.one('SELECT * FROM facts WHERE id=? AND project_id=?',(fid,pid))
        if not f:fail('INVALID_FACT','论文核心或章节任务引用了不属于本项目的研究事实')
        for source_id in db.loads(f['source_ids'],[]):
            origin=db.one('SELECT file_id FROM sources WHERE id=?',(source_id,))
            if remote and (not origin or not security.file_allows_remote(origin['file_id'],pid)):fail('SOURCE_ACCESS_REVOKED','事实依据禁止外发',403)
        facts.append(f)
        synced=evidence.sync_fact(pid,fid)
        if remote and not evidence.allowed_remote(pid,synced['id']):fail('SOURCE_ACCESS_REVOKED','研究事实或其来源禁止外发',403)
        fact_evidence_ids.append(synced['id'])
    artifact_evidence_ids=[]
    for aid in artifact_ids:
        synced=evidence.sync_artifact(pid,aid)
        if remote and not evidence.allowed_remote(pid,synced['id']):fail('SOURCE_ACCESS_REVOKED','研究产物或其来源禁止外发',403)
        artifact_evidence_ids.append(synced['id'])
    from ..citation_writing import packet,apply as apply_citations
    citation_plan=packet(pid,sid,remote=remote,operation=operation)
    planned_ids=citation_plan['evidence_ids'] if citation_plan else []
    ids=list(dict.fromkeys([*c.get('evidence_ids',[]),*fact_evidence_ids,*artifact_evidence_ids,*(evidence_ids or []),*intent_ids,*planned_ids]))
    if len(ids)>80:fail('CONTEXT_BUDGET_EXCEEDED','本单元证据过多，请缩小范围')
    ee=[evidence.get(pid,eid,remote) for eid in ids]
    if s['kind']=='results':
        known={item['id'] for item in ee}
        for row in db.rows("SELECT id FROM evidence_items WHERE project_id=? AND origin_type='artifact' AND kind IN ('test_run','data_result') AND validity='current' ORDER BY created_at DESC,id LIMIT 12",(pid,)):
            if len(ee)>=80:break
            if row['id'] in known or remote and not evidence.allowed_remote(pid,row['id']):continue
            observed=evidence.get(pid,row['id'],remote)
            if observed['version_current']:ee.append(observed);known.add(observed['id'])
    grounding=None
    if snapshot and remote and not code_optional_literature:
        from ..project_grounding import collect as collect_project
        from ..section_evidence_policy import resolve as evidence_policy
        grounding,observed=collect_project(pid,snapshot['id'],{**s,'goal':c.get('goal') or s.get('goal',''),
            'evidence_policy':evidence_policy(s,c)},s['title']+' '+s['goal'],ee)
        known={item['id'] for item in ee}
        added=[item for item in observed if item['id'] not in known]
        ee.extend(added)
        # The agent already investigates its explicit observations in a
        # separate stage. A duplicate navigation dossier adds no new reading.
        if not added and not grounding.get('chapter_materials'):grounding=None
        if len(ee)>80:fail('CONTEXT_BUDGET_EXCEEDED','本节项目依据超过80项，请缩小明确研究范围')
    reference_sources={};reference_units={};reference_readings={}
    for e in ee:
        if e['origin_type']=='document_reading':
            fid=e['payload']['file_id'];file_ids.add(fid);reference_sources.setdefault(fid,[])
            reference_units.setdefault(fid,[]).extend(p['unit_id'] for p in e['payload']['passages'])
            reference_readings.setdefault(fid,[]).append(e['origin_id'])
        if e['origin_type']=='knowledge_unit':
            fid=e['payload']['file_id'];file_ids.add(fid);reference_sources.setdefault(fid,[])
            reference_units.setdefault(fid,[]).append(e['origin_id'])
        if e['origin_type']=='source':
            source=db.one('SELECT file_id FROM sources WHERE id=?',(e['origin_id'],))
            if source:
                file_ids.add(source['file_id']);reference_sources.setdefault(source['file_id'],[]).append(e['origin_id'])
    # Every registered reference must be visible to the writer. Filtering this
    # list by "file_id appears in THIS section's evidence" used to reduce a
    # 31-item bibliography to ~5 usable IDs and produced a 5-entry reference
    # list. Evidence level is marked per item instead, so the model may cite
    # any registered book but may only make concrete claims about full-text
    # ones. The allocation plan guarantees full coverage across chapters.
    from ..literature_allocation import allocate,annotate
    all_reference_rows=db.rows('SELECT * FROM bibliography WHERE project_id=? ORDER BY created_at,id',(pid,))
    all_sections=db.rows('SELECT id,title,kind FROM sections WHERE project_id=?',(pid,))
    if citation_plan:
        all_reference_rows=[r for r in all_reference_rows if r['id'] in citation_plan['reference_ids']]
    reference_plan={sid:citation_plan['reference_ids']} if citation_plan else allocate(all_sections,all_reference_rows)
    section_plan_ids=list(reference_plan.get(sid,[]))
    references=annotate(all_reference_rows,reference_sources,reference_units,reference_readings,section_plan_ids)
    for e in ee:
        if not e['version_current'] or e['validity'] not in ('current','historical'):fail('INPUT_VERSION_CHANGED','证据已过期',409)
    from ..writing_continuity import collect
    from ..writing_task_context import local_continuity,scope
    from ..writing_continuity import outline
    selected=(selection or {}).get('target_node_ids')
    doc=db.loads(current['document'],{}) if current else {}
    if selected and selection.get('reading_scope')=='selected_only':
        continuity,continuity_manifest,continuity_files=local_continuity(pid,sid,doc,selected,'revise',outline(pid),remote=remote)
        continuity_manifest['selection_scope']=continuity['selection_scope']
        payload_selection=continuity['selection_context']
        current={**current,'document':db.dumps({'type':'doc','content':[n for n in doc.get('content',[]) if n.get('attrs',{}).get('nodeId') in selected]})}
    else:
        continuity,continuity_manifest,continuity_files=collect(pid,sid,c.get('depends_on_sections',[]),remote,mode='full_manuscript' if (selection or {}).get('reading_scope')=='full_manuscript' else None)
        if selected:continuity_manifest['selection_scope']=scope(doc,selected)
    related=continuity['related_sections'];versions=continuity_manifest['related_revisions'];file_ids.update(continuity_files)
    payload={'project':{'title':p['title'],'brief':db.loads(p['brief'],{})},'thesis_core':core_content,'section':{'id':sid,'title':s['title'],'kind':s['kind'],'goal':s['goal']},'contract':c,'rules':[{'id':r['id'],'statement':r['statement'],'modality':r['modality'],'scope':r['scope'],'conditions':r.get('conditions',{})} for r in rr],'evidence':[{'id':e['id'],'kind':e['kind'],'conditions':e['conditions'],'payload':e['payload']} for e in ee],'facts':facts,'existing_document':db.loads(current['document'],{}) if current else None,'selection_context':payload_selection if selected and selection.get('reading_scope')=='selected_only' else None,'related_sections':related,'terminology':db.rows('SELECT zh,en FROM terms WHERE project_id=?',(pid,))}
    from ..writing_rule_use import for_context as rule_applications
    payload['rule_applications']=rule_applications(rr,include_statement=True)
    payload['rules']=payload['rule_applications']
    payload['project_inputs']={'rule_package_id':package['id'],'rule_ids':[r['id'] for r in rr],'evidence_ids':[e['id'] for e in ee],'reference_ids':[r['id'] for r in references],'material_evidence_ids':[e['id'] for e in ee if e['kind'] in ('material_observation','literature')]}
    payload['reference_plan']={'section_id':sid,'reference_ids':section_plan_ids,'bibliography_total':len(all_reference_rows),'evidence_levels':{'full_text':sum(1 for r in references if r['evidence_level']=='full_text'),'bibliographic_only':sum(1 for r in references if r['evidence_level']=='bibliographic_only')}}
    from ..section_evidence_policy import resolve,assess
    payload['section_evidence_policy']=resolve(s,c,operation=operation)
    payload['section_evidence_assessment']=assess(payload['section_evidence_policy'],ee,snapshot_id=snapshot['id'] if snapshot else None)
    if payload['section_evidence_assessment']['status']=='needs_material':
        fail('EVIDENCE_INSUFFICIENT','当前章节的必要主张缺少适用原文，已保留现有资料；请补充指定来源或限定主张。',
            assessment=payload['section_evidence_assessment'])
    manifest={'project_id':pid,'section_id':sid,'project_state_revision':head['revision'],'core_version_id':head['core_version_id'],'target_snapshot_id':head['target_snapshot_id'],'contract_version_id':contract_id,'rule_package_id':p['rule_package_id'],'evidence_versions':{e['id']:e['origin_version'] for e in ee},'fact_versions':{f['id']:f['revision'] for f in facts},'related_revisions':versions,'base_revision_id':s['current_revision_id'],'rule_ids':[r['id'] for r in rr],'file_ids':sorted(set(file_ids)|set(continuity_files)),'remote':remote,'profile_fingerprint':profile['route_fingerprint'],'prompt_version':'agent.v1','schema_version':'agent.v1','permissions_hash':digest([(e['id'],evidence.allowed_remote(pid,e['id'])) for e in ee])}
    manifest['section_evidence_policy_hash']=digest(payload['section_evidence_policy'])
    manifest['reference_plan_hash']=digest(section_plan_ids)
    manifest['bibliography_total']=len(all_reference_rows)
    payload.update(continuity);manifest.update(continuity_manifest);manifest['terminology_hash']=digest(payload['terminology'])
    for row,rule in zip(payload['rules'],rr):row['applies_to']=rule.get('applies_to',[])
    if grounding:
        chapter=grounding.pop('chapter_materials',None)
        if chapter:payload['chapter_materials']=chapter
        grounding['hash']=digest({key:value for key,value in grounding.items() if key!='hash'})
        payload['project_grounding']=grounding
        manifest['project_grounding_hash']=grounding['hash']
    from ..section_materials import snapshot as material_snapshot
    from ..resource_refs import source_files
    product_inputs,material_inputs=material_snapshot(pid,sid,remote)
    manifest['section_materials']=material_inputs
    payload['research_products']=[{key:value[key] for key in ('title','text','source_ref','kind','classification')} for value in product_inputs]
    manifest['resource_refs']=[value['source_ref'] for value in product_inputs]
    manifest['file_ids']=sorted(set(manifest['file_ids'])|set(source_files(pid,manifest['resource_refs'])))
    from ..source_payload import compact_reference_metadata
    payload['evidence']=[evidence.for_model(e) for e in ee];payload['references']=[{**{k:r[k] for k in ('id','file_id','source_ids','knowledge_unit_ids','document_reading_ids','verification')},'metadata':compact_reference_metadata(r['metadata'])} for r in references]
    if s['kind']=='results':
        from ..chapter_materials import empty,with_execution_records
        chapter=with_execution_records(payload.get('chapter_materials') or empty(snapshot['id'] if snapshot else None),s,payload['evidence'])
        if chapter['test_cases'] or chapter['execution_records']:payload['chapter_materials']=chapter
    manifest['reference_metadata_hashes']={r['id']:digest(r['metadata']) for r in references}
    manifest['evidence_payload_hashes']={e['id']:e['payload_hash'] for e in ee}
    for item,original in zip(payload['evidence'],ee):
        field='thesis_core' if original['origin_type']=='author' and original['origin_id']==core['id'] else 'contract' if original['origin_type']=='author' and original['origin_id']==contract['id'] else None
        if field:
            if db.loads(original['payload'].get('text'),None)==payload[field]:item['payload']={'context_field':field,'scope':'同一输入中该字段的完整作者声明；不代表实现或运行证据','original_payload_hash':original['payload_hash']}
    payload['evidence']=share_exact_code_text(payload['evidence'])
    manifest['permission_stamps']={e['id']:evidence.permission_stamp(pid,e['id']) for e in ee};manifest['project_brief_hash']=digest(db.loads(p['brief'],{}));manifest['context_policy_version']='phase_scoped.v5.whole_source_retrieval'
    reference_versions={}
    for reference in references:
        version=reference.get('revision')
        if version is None:
            stored=db.one('SELECT revision FROM bibliography WHERE id=? AND project_id=?',(reference.get('id'),pid))
            if not stored:
                fail('INPUT_VERSION_CHANGED','本次引用的文献记录已不存在或不属于当前项目',409)
            version=stored['revision']
        reference_versions[reference['id']]=version
    manifest['reference_versions']=reference_versions
    from ..table_note_policy import resolve as note_policy
    table_notes=note_policy(pid,s,package_id=package['id'],operation=operation)
    payload['table_note_policy']={'auto_generate':table_notes['auto_generate']}
    manifest['table_note_policy']=table_notes
    manifest['operation']=operation
    manifest['rule_modalities']={r['id']:r['modality'] for r in rr}
    manifest['source_evidence']={e['id']:{'source_id':e['origin_id'],'file_id':e['payload'].get('file_id'),'title':db.one('SELECT name FROM files WHERE id=?',(e['payload'].get('file_id'),))['name']} for e in ee if e['origin_type']=='source'}
    manifest['source_evidence'].update({e['id']:{'knowledge_unit_id':e['origin_id'],'file_id':e['payload']['file_id'],'title':db.one('SELECT name FROM files WHERE id=?',(e['payload']['file_id'],))['name']} for e in ee if e['origin_type']=='knowledge_unit'})
    manifest['knowledge_unit_versions']={e['origin_id']:e['payload']['unit_hash'] for e in ee if e['origin_type']=='knowledge_unit'}
    manifest['knowledge_read_scopes']={e['origin_id']:{'parse_id':e['payload']['parse_id'],'scope':e['payload']['scope'],'passage_ids':[p['id'] for p in e['payload']['passages']]} for e in ee if e['origin_type']=='knowledge_unit'}
    manifest['knowledge_selection']=sorted(r['unit_id'] for r in db.rows('SELECT unit_id FROM knowledge_selections WHERE section_id=?',(sid,)))
    manifest['document_reading_versions']={e['origin_id']:e['origin_version'] for e in ee if e['origin_type']=='document_reading'}
    if db.setting('graph_wiki_enabled:'+pid,False):
        from ..knowledge_router import query as knowledge_query
        knowledge=knowledge_query(pid,{'query':s['title']+' '+s['goal'],'namespace':'literature','include_originals':False},remote=remote)
        payload['knowledge_context']={k:knowledge[k] for k in ('route','wiki','graph','scope_note')}
        manifest['knowledge_refs']=knowledge['knowledge_refs'];manifest['file_ids']=sorted(set(manifest['file_ids'])|set(knowledge['file_ids']))
    manifest['source_evidence'].update({e['id']:{'reading_id':e['origin_id'],'file_id':e['payload']['file_id'],'title':db.one('SELECT name FROM files WHERE id=?',(e['payload']['file_id'],))['name']} for e in ee if e['origin_type']=='document_reading'})
    pinned=set(evidence_ids or [])
    for cid in [*core_content.get('claim_versions',[]),*c.get('claim_versions',[])]:pinned.update(row['evidence_id'] for row in db.rows('SELECT evidence_id FROM claim_evidence_links WHERE claim_version_id=?',(cid,)))
    pinned.update(c.get('required_evidence_ids',[]));manifest['pinned_evidence_ids']=sorted(pinned)
    from pathlib import Path
    if snapshot:
        binding=owned('repository',snapshot['binding_id'],pid)
        paths=db.rows('SELECT relative_path FROM repository_snapshot_files WHERE snapshot_id=? ORDER BY relative_path',(snapshot['id'],))
        entry_paths=[row['relative_path'] for row in paths if row['relative_path'].count('/')<=1 and (row['relative_path'].lower().endswith(('readme.md','package.json','pom.xml','build.gradle','requirements.txt')))]
        payload['repository']={'snapshot_id':snapshot['id'],'head_commit':snapshot.get('head_commit'),'project_directory_name':Path(binding['root_path_local']).name,'entry_paths':entry_paths[:12]}
    else:
        payload['repository']={'snapshot_id':None,'available':False,'entry_paths':[],'scope_note':'当前为资料写作；可检索文献、规则、笔记和正文，未提供代码或执行证据。'}
    from ..paper_plan_runtime import attach_agent_context
    attach_agent_context(pid,sid,payload,manifest)
    if manifest.get('paper_plan'):manifest['paper_plan']['project_id']=pid
    apply_citations(pid,sid,payload,manifest,citation_plan,remote,agent=True)
    return payload,manifest

@db.read_session()
@validation_scope(fresh=True)
def extend_evidence(pid,payload,manifest,identities):
    """Add newly read originals without repeating project-wide preparation."""
    from ..source_payload import compact_reference_metadata
    additions=[evidence.get(pid,identity,remote=bool(manifest.get('remote'))) for identity in dict.fromkeys(identities)
               if identity not in manifest['evidence_versions']]
    if len(payload['evidence'])+len(additions)>80:fail('CONTEXT_BUDGET_EXCEEDED','本单元证据过多，请缩小范围')
    references={row['id']:row for row in payload['references']}
    files=set(manifest['file_ids'])
    for item in additions:
        if not item['version_current'] or item['validity'] not in ('current','historical'):
            fail('INPUT_VERSION_CHANGED','补读证据已过期',409)
        identity=item['id'];value=item['payload'];kind=item['origin_type'];fid=value.get('file_id')
        manifest['evidence_versions'][identity]=item['origin_version']
        manifest['evidence_payload_hashes'][identity]=item['payload_hash']
        manifest['permission_stamps'][identity]=evidence.permission_stamp(pid,identity)
        payload['evidence'].append(evidence.for_model(item))
        if fid:
            files.add(fid)
            file=db.one('SELECT name FROM files WHERE id=? AND project_id=?',(fid,pid))
            if not file:fail('INPUT_VERSION_CHANGED','补读原件已不存在',409)
            source={'file_id':fid,'title':file['name']}
            if kind=='source':source['source_id']=item['origin_id']
            elif kind=='knowledge_unit':
                source['knowledge_unit_id']=item['origin_id']
                manifest['knowledge_unit_versions'][item['origin_id']]=value['unit_hash']
                manifest['knowledge_read_scopes'][item['origin_id']]={'parse_id':value['parse_id'],'scope':value['scope'],
                    'passage_ids':[row['id'] for row in value['passages']]}
            elif kind=='document_reading':
                source['reading_id']=item['origin_id']
                manifest['document_reading_versions'][item['origin_id']]=item['origin_version']
            if kind in ('source','knowledge_unit','document_reading'):
                manifest['source_evidence'][identity]=source
                for book in db.rows('SELECT * FROM bibliography WHERE project_id=? AND file_id=?',(pid,fid)):
                    if book['id'] not in references:
                        metadata=db.loads(book['metadata'],{})
                        references[book['id']]={'id':book['id'],'file_id':fid,'verification':book['verification'],
                            'metadata':compact_reference_metadata(metadata),'source_ids':[],
                            'knowledge_unit_ids':[],'document_reading_ids':[]}
                        manifest['reference_metadata_hashes'][book['id']]=digest(metadata)
                        manifest['reference_versions'][book['id']]=book['revision']
                    reference=references[book['id']]
                    if kind=='source':reference['source_ids']=list(dict.fromkeys([*reference['source_ids'],item['origin_id']]))
                    if kind=='knowledge_unit':reference['knowledge_unit_ids']=list(dict.fromkeys([*reference['knowledge_unit_ids'],item['origin_id']]))
                    if kind=='document_reading':
                        reference['document_reading_ids']=list(dict.fromkeys([*reference['document_reading_ids'],item['origin_id']]))
                        reference['knowledge_unit_ids']=list(dict.fromkeys([*reference['knowledge_unit_ids'],*[row['unit_id'] for row in value['passages']]]))
    payload['references']=list(references.values())
    payload['evidence']=share_exact_code_text(payload['evidence'])
    manifest['file_ids']=sorted(files)
    manifest['pinned_evidence_ids']=sorted(set(manifest.get('pinned_evidence_ids',[]))|set(identities))
    manifest['permissions_hash']=digest([(item['id'],evidence.allowed_remote(pid,item['id'])) for item in payload['evidence']])
    payload['project_inputs'].update(evidence_ids=[item['id'] for item in payload['evidence']],
        reference_ids=list(references),material_evidence_ids=[item['id'] for item in payload['evidence'] if item['kind'] in ('material_observation','literature')])
    from ..section_evidence_policy import assess,assess_available
    current=payload['section_evidence_assessment']
    added=assess(payload['section_evidence_policy'],additions,snapshot_id=manifest.get('target_snapshot_id'))
    available=deepcopy(current['available_source_types'])
    for kind,ids in added['available_source_types'].items():available[kind]=list(dict.fromkeys([*available.get(kind,[]),*ids]))
    payload['section_evidence_assessment']=assess_available(payload['section_evidence_policy'],available,blocked=current.get('blocker'))
    if payload['section']['kind']=='results':
        from ..chapter_materials import empty,with_execution_records
        materials=with_execution_records(payload.get('chapter_materials') or empty(manifest.get('target_snapshot_id')),
            payload['section'],payload['evidence'])
        if materials['test_cases'] or materials['execution_records']:payload['chapter_materials']=materials


def share_exact_code_text(items):
    """Share only byte-identical contained passages; keep every ID, condition and locator."""
    result=deepcopy(items);canonical=[]
    for item in sorted(result,key=lambda e:-len(e.get('payload',{}).get('text',''))):
        p=item.get('payload',{});text=p.get('text')
        if not isinstance(text,str) or not p.get('file_sha256') or not p.get('path'):continue
        shared=None
        for other in canonical:
            q=other['payload']
            if p['file_sha256']!=q['file_sha256'] or p['path']!=q['path'] or p['line_start']<q['line_start'] or p['line_end']>q['line_end']:continue
            lines=q['text'].splitlines(keepends=True);a=p['line_start']-q['line_start'];b=p['line_end']-q['line_start']+1
            if ''.join(lines[a:b])==text:shared=other;break
        if shared:
            p.pop('text');p['exact_text_reference']={'evidence_id':shared['id'],'line_start':p['line_start'],'line_end':p['line_end'],'text_hash':digest(text),'note':'相同行原文已完整出现于指定证据，不是摘要'}
        else:canonical.append(item)
    return result

def select_evidence(items,selected):
    selected=set(selected);by_id={item['id']:item for item in items}
    while True:
        references={by_id[key].get('payload',{}).get('exact_text_reference',{}).get('evidence_id') for key in selected if key in by_id}
        references.discard(None)
        if references-set(by_id):fail('INVALID_EVIDENCE','共享原文引用缺少当前授权证据')
        added=references-selected
        if not added:return [item for item in items if item['id'] in selected]
        selected.update(added)

def save_context(step_id,payload,manifest,system,cfg):
    from .packing import fit,estimate as estimate_wire
    fit(payload,manifest,system,cfg)
    from ..source_payload import token_upper_bound
    reserve=int(cfg.get('max_output_tokens',8192));limit=int(cfg.get('context_limit',32000))
    def estimate_payload():
        return estimate_wire(payload,manifest,system,cfg)
    # Optional excerpts may be recovered by the expansion stage. Explicit
    # dependencies and already expanded premises retain their version guards.
    from ..writing_continuity import fit_optional
    fit_optional(payload,manifest,lambda:estimate_payload()+reserve<=limit)
    from ..paper_plan_runtime import validate_manifest
    validate_manifest(manifest.get('project_id') or payload.get('project',{}).get('id') or manifest.get('paper_plan',{}).get('project_id'),manifest,remote=True,context=payload)
    serialized=db.dumps(payload)
    estimate=estimate_payload()
    if estimate+reserve>limit:fail('CONTEXT_BUDGET_EXCEEDED','完整论文正文、必要规则和证据超过预算；未截断全文，请调整已验证的接口上下文配置或缩小项目资料范围',input_estimate=estimate,reserved_output=reserve,limit=limit)
    for profile in ('','gpt-fallback','material-summary'):
        key=security.get_key(profile)
        if key and len(key)>12 and key in serialized:fail('SECRET_IN_CONTEXT','输入中出现已配置凭据，已阻止外发',403)
    identity=db.uid();budget={'input_estimate':estimate,'reserved_generated_total':reserve,'context_limit':limit,'estimate_method':'utf8_bytes_plus_protocol_reserve','reasoning_and_visible_share_limit':'provider_specific_not_double_counted'}
    db.execute('INSERT INTO writing_contexts VALUES(?,?,?,?,?,?,?)',(identity,step_id,blob(manifest),blob(payload),digest(payload),db.dumps(budget),manifest.get('permissions_hash','')))
    return identity

def save_wire_context(step_id,frame,manifest,system,cfg):
    from ..source_payload import token_upper_bound
    estimate=token_upper_bound(system,db.dumps(frame));reserve=int(cfg.get('max_output_tokens',8192));limit=int(cfg.get('context_limit',32000))
    if estimate+reserve>limit:fail('CONTEXT_BUDGET_EXCEEDED','实际协议消息、工具和必要原文超过预算，未发送请求',input_estimate=estimate,reserved_output=reserve,limit=limit)
    identity=db.uid();budget={'input_estimate':estimate,'reserved_generated_total':reserve,'context_limit':limit,'estimate_method':'actual_wire_frame_utf8_bytes_plus_protocol_reserve','scope':'actual_messages_tools_and_provider_state'}
    db.execute('INSERT INTO writing_contexts VALUES(?,?,?,?,?,?,?)',(identity,step_id,blob({**manifest,'context_kind':'actual_wire_frame'}),blob({'system':system,'frame':frame}),digest({'system':system,'frame':frame}),db.dumps(budget),manifest.get('permissions_hash','')))
    return identity
