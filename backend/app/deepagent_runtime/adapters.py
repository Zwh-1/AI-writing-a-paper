from .. import db,security
from . import runner,journal
from .contracts import digest,ResearchStop
from .tool_bridge import WritingAdapter


def _prepared_material_coverage(section,context):
    kind=section.get('kind')
    if context.get('evidence_gaps') or context.get('research_gaps') or context.get('investigation'):
        return []
    if kind in {'requirements','system_design','implementation'}:
        if context.get('project_understanding') and context.get('project_evidence'):
            return ['project_evidence']
        return []
    if kind=='results':
        lanes=[name for name in ('facts','research_products') if context.get(name)]
        return lanes
    if kind in {'introduction','literature','methods'}:
        return ['knowledge_units'] if context.get('knowledge_units') else []
    if kind in {'abstract','abstract_en','conclusion'}:
        return ['paper_draft_sections'] if context.get('paper_draft_sections') else []
    return [name for name in ('knowledge_units','research_products','project_evidence') if context.get(name)]


def _auto_prewrite_skip(task,section,context,manifest):
    from .policy import selected,decision
    if selected(task).get('depth')!='auto':return None
    choice=decision(task,context=context,manifest=manifest)
    if choice.get('reason')!='paper_coordination':return None
    lanes=_prepared_material_coverage(section,context)
    return lanes or None

def investigate(task,step,session,profile,payload,manifest,*,allowed_tools=None,**kwargs):
    adapter=WritingAdapter(task,step,session,profile,payload,dict(manifest),allowed_tools)
    repair=payload.get('operation') in ('repair','evidence_repair')
    result=runner.run(task,adapter,mode='evidence_repair' if repair else 'chapter_research',episode_key=step['id'])
    observations=db.rows('SELECT id FROM tool_observations WHERE step_id=? ORDER BY rowid',(step['id'],))
    value={'summary':result['summary'],'evidence_ids':adapter.evidence_ids(),'tool_observation_ids':[r['id'] for r in observations],
        'limit_reached':result['status']=='limited','unresolved':[g['reason'] for g in result['gaps']],
        'research_run_id':result['run_id'],'research_questions':result['questions'],'research_findings':result['findings'],'research_gaps':result['gaps']}
    # The coordinator also needs product/guidance bundles, not only evidence IDs.
    from ..writing_tool_runtime import _collect_result
    collected=_collect_result(task['project_id'],session,step,value)
    return {**value,'material_bundles':collected['material_bundles']}

def prewrite(task,section,state):
    from .policy import enabled
    context=state['context'];manifest=state['manifest']
    if not enabled(task,context=context,manifest=manifest):return state
    covered=_auto_prewrite_skip(task,section,context,manifest)
    if covered:
        manifest['deep_prewrite_decision']={'status':'skipped','reason':'prepared_materials_available_no_recorded_gaps',
            'evidence_lanes':covered,'research_depth':'auto'}
        return {**state,'context':context,'manifest':manifest}
    from ..writing_tool_runtime import collect,augment_context
    from ..writing_flow import merge_context,sync_manifest
    result=collect(task,section,(section['title']+' '+section.get('goal',''))[:2000],operation='deep_prewrite',initial_context=state['context'],initial_manifest=state['manifest'])
    from ..writing_agent import evidence
    supplied=[evidence.get(task['project_id'],identity,remote=True) for identity in result.get('evidence_ids',[])]
    merge_context(context,{'project_evidence':[{**evidence.for_model(e),'origin_type':e['origin_type'],'origin_version':e['origin_version'],'file_id':e['payload'].get('file_id')} for e in supplied]})
    augment_context(task['project_id'],context,manifest,result)
    merge_context(context,result['context'])
    for key,value in result['manifest'].items():
        if isinstance(value,dict):manifest[key]={**manifest.get(key,{}),**value}
        elif isinstance(value,list):manifest[key]=list({digest(x):x for x in [*manifest.get(key,[]),*value]}.values())
        else:manifest[key]=value
    context['research_questions']=result.get('research_questions',[]);context['research_findings']=result.get('research_findings',[]);context['research_gaps']=result.get('research_gaps',[])
    manifest['research_run_id']=result['research_run_id'];sync_manifest(task['project_id'],context,manifest)
    return {**state,'context':context,'manifest':manifest}

class ReadingAdapter:
    """Question-scoped assistant adapter. It never invents a chapter session."""
    def __init__(self,task,payload,manifest,profile,catalog=None):
        from copy import deepcopy
        self.task=task;self.payload=deepcopy(payload);self.manifest=deepcopy(manifest);self.initial_manifest=deepcopy(manifest);self.profile=profile
        self.originals=deepcopy(payload.get('originals',[]))
        self.payload.pop('originals',None)
        if self.originals:self.payload['material_catalog']=[{**{k:item[k] for k in ('source_id','title','classification','parse_id') if k in item},'total_cp':len(item.get('text','')),'units':item.get('units',[])[:30],'unit_count':len(item.get('units',[])),'unit_catalog_complete':len(item.get('units',[]))<=30} for item in self.originals]
        self.sections=deepcopy(payload.get('sections',[]))
        self.payload['sections']=[{k:s[k] for k in ('section_id','revision_id','candidate_hash','title') if k in s} for s in self.sections]
        self.base_refs=list(manifest.get('resource_refs',[]))
        self.reading_catalog=catalog or []
        self.locations={(s['section_id'],s['revision_id'],p['node_id']) for s in payload.get('sections',[]) for p in s.get('paragraphs',[]) if p.get('node_id')}
        def schema(name,description,properties,required=()):return {'type':'function','function':{'name':name,'description':description,'parameters':{'type':'object','properties':properties,'required':list(required),'additionalProperties':False}}}
        self.catalog=[schema('search_materials','按问题搜索本次冻结的材料目录；结果只是导航',{'query':{'type':'string'}},['query']),schema('read_material','读取冻结目录中的原文单元；过长时用字符区间补读',{'unit_id':{'type':'string'},'start_cp':{'type':'integer'},'end_cp':{'type':'integer'}},['unit_id'])]
        if self.originals:self.catalog.append(schema('read_research_product','读取已选材料原文，默认最多6000字符，可按区间分页。书目、摘要、笔记及既有推论须保留其用途与局限。',{'source_id':{'type':'string'},'start_cp':{'type':'integer','minimum':0},'end_cp':{'type':'integer','minimum':1}},['source_id']))
        if self.sections:self.catalog.append(schema('read_research_section','读取冻结章节原文并返回可引用passage_id；长段落按最多6000字符分页。只给section_id返回段落目录。',{'section_id':{'type':'string'},'node_id':{'type':'string'},'offset':{'type':'integer','minimum':0},'start_cp':{'type':'integer','minimum':0},'end_cp':{'type':'integer','minimum':1}},['section_id']))
        if manifest.get('conversation_id'):self.catalog.append(schema('read_conversation_history','分页读取本任务冻结的会话原话，保留历史约束；历史不是论文证据。',{'cursor':{'type':'string'}}))
        from ..mcp_integration.catalog import tools_for_task
        capabilities=set(manifest.get('assistant_agent_snapshot',{}).get('capabilities',[]))
        from .tool_bridge import readonly_mcp
        self.catalog.extend(t['schema'] for t in tools_for_task(task,'chat') if set(t['binding']['policy']['required_agent_capabilities'])<=capabilities and readonly_mcp(t))

    def operations(self):
        if not getattr(self,'run_id',None):return []
        return db.rows("SELECT o.* FROM deepagent_operations o JOIN deepagent_runs r ON r.id=o.run_id WHERE r.task_id=? AND o.run_id=? AND o.kind='business_tool' AND o.state='completed'",(self.task['id'],self.run_id))

    def validate(self):
        from ..knowledge_lineage import validation_scope
        with validation_scope(fresh=True):return self._validate()

    def _validate(self):
        from .. import resource_refs
        refs=[*self.base_refs,*[r['source_ref'] for r in self.reading_catalog]]
        for op in self.operations():
            refs.extend(db.loads(op['source_refs_json'],[]))
            history=(journal.read(op['result_blob']) or {}).get('conversation_history')
            if history:
                old=self.manifest.get('conversation_history',{}).get('messages',[])
                self.manifest['conversation_history']={'conversation_id':self.manifest['conversation_id'],'messages':list({m['id']:m for m in [*old,*history['messages']]}.values())}
            if op['mcp_call_id']:
                from ..mcp_integration.executor import authorized_result
                authorized_result(self.task['project_id'],op['mcp_call_id'])
        refs=list({digest(r):r for r in refs}.values())
        for at in range(0,len(refs),500):resource_refs.validate(self.task['project_id'],refs[at:at+500],remote=True)
        from ..tasks import _validate_model_presend,_validate_model_source_inputs
        self.manifest['resource_refs']=refs
        _validate_model_source_inputs(self.task['project_id'],self.manifest);_validate_model_presend(self.task,self.manifest)
        for sid,rid in self.manifest.get('related_revisions',{}).items():
            section=db.one('SELECT current_revision_id FROM sections WHERE id=? AND project_id=?',(sid,self.task['project_id']))
            if not section or section['current_revision_id']!=rid:raise ResearchStop('stale','核查所用章节版本已变化')
        return refs

    def invoke(self,name,args,cid):
        from .. import resource_refs,knowledge_units
        pid=self.task['project_id']
        if name=='read_conversation_history':
            from ..conversation_history import page
            data=page(self.task,self.manifest['conversation_id'],args.get('cursor'),limit=20)
            return {'data':data,'conversation_history':{'messages':[{'id':m['id'],'revision':m['revision']} for m in data['messages']]}}
        if name=='read_research_product':
            item=next((x for x in self.originals if x['source_id']==args['source_id']),None)
            if not item:raise ResearchStop('stale','材料不在冻结研究范围内')
            ref=item['source_ref'];resource_refs.validate(pid,[ref],remote=True)
            units=item.get('units',[])
            for at in range(0,len(units),500):resource_refs.validate(pid,[u['source_ref'] for u in units[at:at+500]],remote=True)
            from .reading import excerpt,can_support
            part=excerpt(item['text'],args.get('start_cp',0),args.get('end_cp'),source_ref=ref,can_support=can_support(pid,ref))
            return {'data':{'source_id':item['source_id'],'title':item['title'],'classification':item['classification'],'text':part['excerpt'],**{k:part[k] for k in ('passage_id','start_cp','end_cp','total_cp')}},'source_refs':[ref],'reading_receipt':{'provided_passages':[part]}}
        if name=='read_research_section':
            section=next((s for s in self.sections if s['section_id']==args['section_id']),None)
            if not section:raise ResearchStop('stale','章节不在冻结的核查范围内')
            paragraphs=section.get('paragraphs',[])
            if not args.get('node_id'):
                offset=args.get('offset',0)
                return {'data':{'section_id':section['section_id'],'revision_id':section['revision_id'],'items':[{'node_id':p['node_id'],'preview':p.get('text','')[:100],'navigation_only':True} for p in paragraphs[offset:offset+30]],'next_offset':offset+30 if offset+30<len(paragraphs) else None}}
            paragraph=next((p for p in paragraphs if p['node_id']==args['node_id']),None)
            if not paragraph:raise __import__('fastapi').HTTPException(422,{'code':'INVALID_RANGE','message':'段落定位不存在，请从目录选择node_id'})
            from .reading import excerpt
            part=excerpt(paragraph.get('text',''),args.get('start_cp',0),args.get('end_cp'),section_id=section['section_id'],revision_id=section['revision_id'],candidate_hash=section.get('candidate_hash'),node_id=paragraph['node_id'],can_support=True)
            return {'data':{**part,'text':part['excerpt']},'reading_receipt':{'provided_passages':[part]}}
        if name.startswith('mcp__'):
            from ..mcp_integration.bridge import execute
            result=execute(self.task,name,args,cid,'chat')
            return {**result,'source_refs':result.get('data',{}).get('source_refs',[])}
        if name=='search_materials':
            from ..parsers import tokens
            words=set(tokens(args['query']).split());items=[]
            for ref in self.reading_catalog:
                u=knowledge_units.get(pid,ref['id'],True);score=len(words&set(tokens(u['text']).split()))
                if score:items.append({'unit_id':u['id'],'preview':u['text'][:240],'score':score,'navigation_only':True})
            return {'data':{'items':sorted(items,key=lambda x:(-x['score'],x['unit_id']))[:30]}}
        ref=next((r for r in self.reading_catalog if r['id']==args['unit_id']),None)
        if not ref:raise ResearchStop('stale','原文不在冻结的研究范围内')
        resource_refs.validate(pid,[ref['source_ref']],remote=True)
        data=knowledge_units.read(pid,args['unit_id'],True,before=0,after=0,max_chars=12000,start=args.get('start_cp'),end=args.get('end_cp'))
        from ..reading_context import receipt
        receipt_id,reading=receipt(pid,data,question=self.payload.get('question',self.payload.get('research_question','')),requested=args,task=self.task)
        return {'data':data,'reading_receipt_ref':receipt_id,'reading_receipt':reading,'source_refs':[ref['source_ref']] if data['status']=='read' else []}

    def citations(self):
        from .reading import citations
        return citations(self.operations())

    @property
    def read_locations(self):
        return {(c['section_id'],c['revision_id'],c['node_id']) for c in self.citations() if c.get('section_id')}

    def provided_ids(self):
        provided=set();passages=set()
        for op in self.operations():
            value=journal.read(op['result_blob']) or {}
            for ref in value.get('source_refs',[]):provided.add(ref['id']);passages.add(ref['id'])
            for part in value.get('reading_receipt',{}).get('provided_passages',[]):passages.add(part['passage_id'])
        return provided,passages

    def supporting_ids(self):
        from .reading import can_support
        identities=set()
        for op in self.operations():
            value=journal.read(op['result_blob']) or {}
            refs=value.get('source_refs',[])
            identities.update(ref['id'] for ref in refs if can_support(self.task['project_id'],ref))
            identities.update(part['passage_id'] for part in value.get('reading_receipt',{}).get('provided_passages',[]) if part.get('can_support') or any(can_support(self.task['project_id'],ref) for ref in refs))
        return identities

def assistant_chat(task,payload,system,file_ids,images,source_refs,manifest_extra,call):
    if images:raise ResearchStop('failed','深入研究当前支持文字资料，请使用标准模式分析图片')
    from ..reading_context import catalog
    from ..writing_agent import profiles
    body=db.loads(task['payload'],{})
    profile=profiles.create(task['project_id'],{'role':'investigate','configuration':{'route':'gpt','tool_mode':'native'}}) if body.get('provider_profile')=='gpt' else profiles.current_default(task['project_id'])
    manifest={**manifest_extra,'resource_refs':source_refs,'file_ids':file_ids,'conversation_id':body.get('conversation_id')}
    compact={k:payload[k] for k in ('project_memory','conversation_memory','personal_notes','requirements','messages','history_scope') if k in payload}
    if payload.get('current_document'):compact['sections']=[payload['current_document']]
    compact['research_question']=next((x['text'] for x in reversed(payload.get('messages',[])) if x['role']=='user'),'')
    compact['material_catalog']=[{k:item[k] for k in ('source_id','file_id','name','locator') if k in item} for item in payload.get('originals',[])]
    compact['agent_instructions']=system
    products=[]
    for item in payload.get('research_products',[]):
        products.append({'source_id':item['source_ref']['id'],**item})
    if products:compact['originals']=products
    if body.get('section_id'):
        manifest['related_revisions']={body['section_id']:body['revision_id']}
    adapter=ReadingAdapter(task,compact,manifest,profile,catalog(task))
    adapter.allow_edit=bool(body.get('allow_edit'))
    adapter.edit_document=db.loads(db.one('SELECT document FROM revisions WHERE id=?',(body['revision_id'],))['document']) if adapter.allow_edit else None
    adapter.locked_nodes={p['node_id'] for s in adapter.sections for p in s.get('paragraphs',[]) if p.get('locked')}
    if adapter.allow_edit:adapter.payload['edit_contract']='用户允许提出待采用改写时，可在最终报告suggested_edits给出node_id,before,after；先读取对应正文，before必须唯一匹配原文，不触碰锁定段落。'
    result=runner.run(task,adapter,mode='assistant_research',episode_key=body.get('message_id',task['id']))
    ids,_=adapter.provided_ids();cited=sorted({identity for f in result['findings'] for identity in f['evidence_ids']} & ids)
    additional=[]
    for op in adapter.operations():additional.extend(db.loads(op['source_refs_json'],[]))
    return {'text':result['summary']+'\n\n'+'\n'.join(f['statement'] for f in result['findings']),
        'citations':cited,'gaps':[g['reason'] for g in result['gaps']],'operations':result['suggested_edits'],'_mcp_source_refs':additional,
        '_mcp_call_ids':[op['mcp_call_id'] for op in adapter.operations() if op['mcp_call_id']],
        '_reading_receipts':[journal.read(op['result_blob'])['reading_receipt_ref'] for op in adapter.operations() if journal.read(op['result_blob']).get('reading_receipt_ref')],
        '_history_messages':[m for op in adapter.operations() if op['purpose']=='read_conversation_history' for m in (journal.read(op['result_blob']) or {}).get('data',{}).get('messages',[])],
        'research_run_id':result['run_id']},None

def standalone(task,body):
    from ..writing_agent import profiles
    from .. import resource_refs
    refs=body.get('source_refs',[]);resource_refs.validate(task['project_id'],refs,remote=True)
    originals=[];catalog=[]
    if refs:
        from .reading import product
        originals=[product(task['project_id'],ref) for ref in refs]
    for ref in refs:
        if ref['type']=='unit':catalog.append({'id':ref['id'],'source_ref':ref})
    sections=[];related={}
    for sid,rid in body.get('section_versions',{}).items():
        from ..assistant_context import section
        row,revision,_,paragraphs,_=section(task['project_id'],sid,rid)
        related[sid]=revision['id'];sections.append({'section_id':sid,'revision_id':rid,'paragraphs':paragraphs,'title':row['title']})
    adapter=ReadingAdapter(task,{'question':body['question'],'sections':sections,'originals':originals},
        {'resource_refs':refs,'related_revisions':related},profiles.current_default(task['project_id']),catalog)
    return runner.run(task,adapter,mode=body.get('mode','paper_research'),episode_key=body.get('episode_key','standalone'))
