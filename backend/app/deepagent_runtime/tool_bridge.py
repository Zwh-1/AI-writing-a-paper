from .. import db,resource_refs
from .contracts import digest,ResearchStop
from . import journal

READ_ONLY_EXCLUDED={'request_check','record_document_findings'}
def readonly_mcp(tool):
    entry=tool['entry'];annotations=entry.get('annotations') or entry.get('raw',{}).get('annotations') or {}
    return annotations.get('readOnlyHint') is True and not annotations.get('destructiveHint',False) and 'tool:'+entry['name'] not in tool['binding']['policy'].get('write_operations',[])

def call_id(run,path,sdk_id):
    if not isinstance(sdk_id,str) or not sdk_id:raise ResearchStop('failed','工具调用缺少稳定ID')
    return 'deep:'+digest([run['id'],path,sdk_id])

def request_call_id(task,run,payload,adapter):
    if payload['name'].startswith('mcp__'):
        from ..mcp_integration.catalog import tools_for_task
        purpose='collect_materials' if hasattr(adapter,'step') else 'chat'
        item=next((t for t in tools_for_task(task,purpose) if t['alias']==payload['name']),None)
        if item and readonly_mcp(item):
            # Same authorized read within one frozen run shares the MCP ledger,
            # including its input continuation. Business operations remain distinct.
            return 'deep:shared:'+digest([run['id'],item['binding']['id'],item['binding']['revision'],item['catalog_id'],payload['name'],payload['arguments']])
    return call_id(run,payload['execution_path'],payload['tool_call_id'])

def invoke(task,run,operation,payload,adapter):
    identity=payload['name'];args=payload['arguments'];cid=request_call_id(task,run,payload,adapter)
    if identity not in {t['function']['name'] for t in adapter.catalog}:raise ResearchStop('failed','研究工具超出冻结目录')
    from jsonschema import validate
    from jsonschema.exceptions import ValidationError
    schema=next(t['function']['parameters'] for t in adapter.catalog if t['function']['name']==identity)
    try:validate(args,schema)
    except ValidationError as error:
        from fastapi import HTTPException
        raise HTTPException(422,{'code':'INVALID_TOOL_ARGUMENTS','message':'参数不符合冻结目录'}) from error
    from .context import scope
    with scope(run,operation):
        if identity in ('send_agent_message','read_agent_messages'):
            from .collaboration import invoke as communicate
            try:result=communicate(task,run,operation,identity,args,adapter)
            except ValueError as error:
                from fastapi import HTTPException
                raise HTTPException(422,{'code':'INVALID_TOOL_ARGUMENTS','message':str(error)}) from error
        elif identity=='read_research_report':
            from .reports import page
            from .collaboration import enabled
            result=page(run,args,include_critic=enabled(task))
        else:result=adapter.invoke(identity,args,cid)
    return result,cid

class WritingAdapter:
    def __init__(self,task,step,session,profile,payload,manifest,allowed=None):
        from ..writing_agent import tools
        from ..mcp_integration.catalog import tools_for_task
        from copy import deepcopy
        self.task=task;self.step=step;self.session=session;self.profile=profile;self.manifest=manifest;self.initial_manifest=deepcopy(manifest)
        # Keep source text behind host read tools. Sending the complete legacy
        # context again defeats isolated specialist contexts and overfills 32K models.
        source=payload.get('context') or payload
        self.payload={k:deepcopy(source[k]) for k in ('project','thesis_core','section','contract','task_spec','rules','terminology','project_memory','skill_catalogue','requests','candidate_hash','repair_iteration') if k in source}
        # The host freezes chapter-specific questions before research starts.
        # Summaries/cards remain navigation; experts must read the originals.
        required=source.get('required_questions') or payload.get('required_questions')
        if not required and source.get('section'):
            from ..research_cards import chapter_questions
            required=chapter_questions(source['section'])
            question=payload.get('query') or source.get('query') or source.get('contract',{}).get('goal')
            if question:required=[{'id':'research:task','question':str(question)},*required]
        if required:self.payload['required_questions']=[{'id':q['id'],'question':q['question']} for q in required]
        from ..ai_runtime.policy import frozen
        skills=frozen(task).get('skills')
        if skills and skills['policy']['enabled']:self.payload['skill_catalogue']=[{k:s[k] for k in ('id','description','version')} for s in skills['catalogue']]
        self.payload.update(query=payload.get('query') or source.get('query') or source.get('contract',{}).get('goal',''),
            evidence_catalog=[{k:item[k] for k in ('id','title','kind','origin_type','locator','conditions') if k in item} for item in source.get('evidence',source.get('project_evidence',[]))],
            target_snapshot_id=session.get('target_snapshot_id'),source_boundary='仅提供材料目录；具体原文必须通过工具读取。未读取来源不能作为研究发现的证据。')
        # Project memory that did not fit the prompt budget is named in the
        # system message; these read-only handles let an expert expand it.
        permitted={'search_writing_materials','read_writing_materials','list_literature_documents','open_literature_document','read_document_outline','read_document_range','get_evidence','load_skill','read_section_range','search_code','read_code','resolve_symbol','get_run_evidence','search_memory','read_memory','list_memory_files','read_memory_file'}
        if allowed is not None:permitted &= set(allowed)
        self.catalog=tools.investigation_catalog(native=True,include_knowledge=bool(manifest.get('knowledge_refs')),include_code=bool(session.get('target_snapshot_id')),allowed_tools=permitted)
        self.catalog += [t['schema'] for t in tools_for_task(task,'collect_materials') if (allowed is None or t['alias'] in allowed) and readonly_mcp(t)]
        if task['kind']=='write_paper':
            self.catalog += [{'type':'function','function':{'name':'search_prior_research','description':'搜索本整篇任务已完成章节的问题覆盖与研究发现。返回派生分析，仍须get_evidence核对原文。','parameters':{'type':'object','properties':{'query':{'type':'string'}},'required':['query'],'additionalProperties':False}}}]

    def validate(self):
        from ..knowledge_lineage import validation_scope
        with validation_scope(fresh=True):return self._validate()

    def _validate(self):
        from ..writing_agent.coordinator import assert_lease
        assert_lease(self.step['id'],self.task['attempt'])
        from ..tasks import _validate_model_presend,_validate_model_source_inputs
        _validate_model_source_inputs(self.task['project_id'],self.manifest);_validate_model_presend(self.task,self.manifest)
        # Recompute guards from immutable tool observations, including derived summaries.
        from ..writing_tool_runtime import _collect_result,_validate_result
        evidence_ids=self.evidence_ids()
        signature=(tuple(evidence_ids),tuple((r['id'],r['result_blob']) for r in db.rows('SELECT id,result_blob FROM tool_observations WHERE step_id=? ORDER BY rowid',(self.step['id'],))))
        if getattr(self,'_collected_signature',None)!=signature:
            self._collected=_collect_result(self.task['project_id'],self.session,self.step,{'summary':'','evidence_ids':evidence_ids,'limit_reached':False});self._collected_signature=signature
        from copy import deepcopy
        partial=deepcopy(self._collected)
        _validate_result(self.task['project_id'],partial)
        for key,value in partial['manifest'].items():
            if isinstance(value,dict):self.manifest[key]={**self.manifest.get(key,{}),**value}
            elif isinstance(value,list):self.manifest[key]=list({digest(x):x for x in [*self.manifest.get(key,[]),*value]}.values())
        return partial['manifest'].get('resource_refs',[])

    def invoke(self,name,args,cid):
        if name=='search_prior_research':
            from .paper import prior_questions
            return prior_questions(self.task,args['query'])
        if name.startswith('mcp__'):
            from ..mcp_integration.bridge import execute
            return execute(self.task,name,args,cid,'collect_materials',self.step['id'])
        from ..writing_agent.tools import execute
        return execute(self.task['project_id'],self.step['id'],name,args,cid,self.session.get('target_snapshot_id'))

    def evidence_ids(self):
        identities=[]
        for row in db.rows('SELECT * FROM tool_observations WHERE step_id=?',(self.step['id'],)):
            result=journal.read(row['result_blob']);data=result.get('data',{})
            if isinstance(data,dict):
                if data.get('evidence_id'):identities.append(data['evidence_id'])
                identities.extend(data.get('compatibility',{}).get('evidence_ids',[]))
            identities.extend(result.get('observed_evidence_ids',[]))
        from ..writing_tool_runtime import current_evidence
        return current_evidence(self.task['project_id'],identities)

    def provided_ids(self):
        # Initial evidence entries are navigation only. Only persisted read
        # observations prove that the SDK received a source's text.
        evidence_ids=set(self.evidence_ids());passages=set()
        def walk(value):
            if isinstance(value,dict):
                if isinstance(value.get('passage_id'),str):passages.add(value['passage_id'])
                if isinstance(value.get('passage_ids'),list):passages.update(x for x in value['passage_ids'] if isinstance(x,str))
                for child in value.values():walk(child)
            elif isinstance(value,list):
                for child in value:walk(child)
        for row in db.rows('SELECT result_blob FROM tool_observations WHERE step_id=?',(self.step['id'],)):walk(journal.read(row['result_blob']))
        return set(evidence_ids),passages

    def citations(self):
        from .reading import citations
        return citations(db.rows('SELECT result_blob FROM tool_observations WHERE step_id=?',(self.step['id'],)))
