"""Read a balanced, snapshot-bound project evidence set before thesis writing.

File names and static edges are navigation only. Every usable observation is
an immutable evidence item carrying the exact bytes and line range read.
"""
from pathlib import PurePosixPath
import re
from copy import deepcopy
from . import db
from .writing_agent.common import digest

VERSION='project_grounding.v2'
CATEGORIES={
    'overview':r'(?:^|/)readme(?:\.[a-z-]+)?\.md$|(?:需求|项目说明|系统说明)',
    'configuration':r'(?:^|/)(?:package\.json|pyproject\.toml|cargo\.toml|hardhat\.config\.[jt]s)$',
    'entry':r'(?:^|/)(?:routes?|controllers?|pages?|app)(?:/|\.)|(?:^|/)(?:server|main)\.[a-z]+$',
    'business':r'(?:^|/)(?:services?|usecases?|domains?|modules?)/|service\.[jt]s$',
    'data':r'(?:^|/)(?:schema|models?|entities|migrations?|prisma|database)(?:/|\.)|\.(?:sql|prisma)$',
    'contracts':r'(?:^|/)contracts?/.*\.sol$',
    'permissions':r'(?:^|/)(?:auth|permissions?|security|guards?)(?:/|\.)|(?:auth|permission|guard|verifier)(?:service)?\.[jt]s$',
    'tests':r'(?:^|/)(?:tests?|test-support|__tests__|spec|mocks?|fixtures?)(?:/|\.)|\.(?:test|spec)\.',
}
QUESTIONS={
    'overview':'项目面向哪些对象和场景，解决什么问题？',
    'configuration':'项目实际声明了哪些技术和启动入口，配置与运行证据如何区分？',
    'entry':'用户从哪个入口发起业务，输入怎样进入后续处理？',
    'business':'关键业务经过哪些处理步骤，模块如何协作，失败时怎样处理？',
    'data':'哪些实体和状态参与业务，数据怎样创建、更新与关联？',
    'contracts':'应用合约承担哪些业务约束，链上与链下如何衔接？',
    'permissions':'谁可以执行哪些操作，权限、验证和异常分支在哪里落实？',
    'tests':'测试定义覆盖哪些行为，有无独立的执行记录？',
}
ORDER={
    'introduction':('overview','business'),
    'literature':('overview',),
    'requirements':('overview','entry','business','permissions','data','configuration','contracts','tests'),
    'system_design':('overview','configuration','entry','business','data','contracts','permissions','tests'),
    'implementation':('overview','entry','business','contracts','data','permissions','configuration','tests'),
    'results':('overview','tests','business','permissions','configuration','contracts','entry','data'),
    'conclusion':('overview',),
    'abstract':('overview',),
}
DEPENDENCY=re.compile(r'(?:^|/)(?:node_modules|third_party|third-party|\.git)(?:/|$)|^(?:vendor|external|dist|build|coverage|logs)(?:/|$)',re.I)


def categories(path):
    result=[key for key,pattern in CATEGORIES.items() if re.search(pattern,path,re.I)]
    if PurePosixPath(path).suffix.lower() in {'.md','.txt','.rst'}:
        return [key for key in result if key=='overview']
    if PurePosixPath(path).suffix.lower() in {'.json','.yaml','.yml','.toml'}:
        return [key for key in result if key=='configuration']
    # A test named auth/model/service is evidence of test definitions, not a
    # substitute for the production permission, data or business modules.
    if 'tests' in result:return ['tests']
    return result


def _rank(path,query):
    words=set(re.findall(r'[a-z][a-z0-9_]{2,}',query.lower()))
    value=path.lower()
    app_source=bool(re.search(r'^(?:backend|frontend)/(?!scripts/|public/|deployments/)|^contracts/contracts/|^(?:src|app|server|client)/',value))
    shell_only=PurePosixPath(path).stem.lower() in {'index','types','interfaces','layout','errors'}
    return (0 if app_source or '/' not in path else 1,-sum(word in value for word in words),
            int(shell_only),len(PurePosixPath(path).parts),len(path),path)


def implementation_ranges(units, query, total_lines, head_end, prefer_implementation=False):
    """Read matching implementations even when a symbol is longer than 110 lines."""
    words=set(re.findall(r'[a-z][a-z0-9]{2,}', re.sub(r'([a-z])([A-Z])', r'\1 \2', query).lower()))
    def score(unit):
        symbol=re.sub(r'([a-z])([A-Z])', r'\1 \2', unit.get('symbol','')).lower()
        return (-sum(word in symbol for word in words),
                unit.get('kind') not in ('function','variable'),unit['line_start'])
    ordered=sorted(units,key=score)
    selected=[unit for unit in ordered if score(unit)[0]<0][:3]
    if not selected:
        selected=next(([unit] for unit in ordered if unit['line_end']>head_end),[])
    ranges=[]; gaps=[]
    for unit in selected:
        start=max(1,unit['line_start']);end=min(total_lines,unit['line_end'])
        if end<start:continue
        stop=end
        ranges.extend((line,min(stop,line+109)) for line in range(start,stop+1,110))
        if stop<end:gaps.append({'line_start':stop+1,'line_end':end,
            'symbol':unit.get('symbol'),'reason':'实现体尚有未读范围，需定向补读，不能据此声称完整实现已核实'})
    head=(1,min(total_lines,head_end))
    if not any(start<=head[0] and stop>=head[1] for start,stop in ranges):
        ranges=[*ranges,head] if prefer_implementation else [head,*ranges]
    return list(dict.fromkeys(ranges)),gaps


def compact_reading(row):
    value={key:row[key] for key in ('path','categories','evidence_id','line_start','line_end','file_sha256') if key in row}
    if row.get('complete_lines') is False:
        value.update({key:row[key] for key in ('char_start','char_end') if key in row})
        value['complete_lines']=False
    return value


@db.read_session()
def _capability_view(pid,snapshot_id,query,section):
    """Offer a capability shortlist for the chapter question, never code text.

    Grounding already reads exact ranges for the questions it will ask, so the
    catalogue here is navigation only: it tells the model which modules exist
    and which one the current question is about, without adding bytes to the
    evidence set or claiming anything is implemented. A missing index is not an
    error; grounding then proceeds exactly as before.
    """
    if not isinstance(query,str) or not query.strip():
        return {'status':'not_requested','capabilities':[]}
    # Grounding is a hot path: if the index was never published, say so and move
    # on rather than spending minutes deriving one inside a chapter request.
    ready=db.one("SELECT status FROM capability_indexes WHERE snapshot_id=? AND status='ready'",(snapshot_id,))
    if not ready:
        return {'status':'not_built','capabilities':[],
                'next_action':'需要时显式建立能力索引后，本章取材会附带能力清单'}
    try:
        from . import capability_match
        matched=capability_match.match(pid,snapshot_id,query,limit=8,token_budget=1200)
        return {'status':'available','index_version':matched.get('index_version'),
                'requirements':query[:200],
                'capabilities':[{'capability_id':row['capability_id'],'name':row['name'],
                    'summary':row['summary'],'kind':row['kind'],'entry_path':row['entry_path'],
                    'scenarios':row['scenarios'][:2],
                    'core_symbols':[item['name'] for item in row['symbols'][:6]],
                    'code_paths':[item['relative_path'] for item in row['code_paths'][:6]]}
                    for row in matched['capabilities']],
                'gaps':matched.get('gaps',[]),
                'policy':'能力清单只用于定位模块；实现细节仍须依据project_evidence中的实际原文。'}
    except Exception as error:
        return {'status':'unavailable','capabilities':[],
                'reason':type(error).__name__,
                'policy':'能力索引不可用不阻止取材；按project_evidence中的实际原文继续。'}


def collect(pid,snapshot_id,section,query,existing=(),max_bytes=48000,max_observations=24):
    from .writing_agent import repository,evidence
    from .project_retrieval import config
    policy=config(pid);max_bytes=min(max_bytes,policy['max_read_bytes']);max_observations=min(max_observations,policy['max_observations'])
    snapshot=repository.get_snapshot(pid,snapshot_id)
    from .project_source_identity import get as source_identity
    source=source_identity(pid,snapshot['binding_id'],snapshot)
    diagnostic_source=source['source_kind']=='frozen_copy'
    from . import project_map
    map_rows=list(project_map.iter_files(pid,snapshot_id))
    map_by_path={row['relative_path']:row for row in map_rows}
    paths=list(map_by_path)
    own=[path for path in paths if not DEPENDENCY.search(path) and PurePosixPath(path).name not in
         {'AGENTS.md','AI_AGENT_RULES.md','CODEX.md','CLAUDE.md','GEMINI.md'}]
    # The actual project overview informs navigation relevance, never supplies
    # unobserved implementation facts. It is also registered below as an exact
    # reading range. Domain terms beat generic names such as migration/config.
    overview=next((path for path in own if path.lower()=='readme.md'),None)
    if overview:
        heading=map_by_path[overview]['summary']
        query+=' '+' '.join(re.findall(r'\b[A-Za-z][A-Za-z0-9_]{2,}\b',heading)[:24])
    from .section_evidence_policy import kind as chapter_kind
    section={**section,'kind':chapter_kind(section)}
    order=ORDER.get(section.get('kind'),tuple(CATEGORIES))
    if section['kind']=='literature' and section.get('evidence_policy',{}).get('code_required'):
        order=('overview','business','contracts','entry','permissions','data')
    selected=[];by_category={};retrieval_rows={};selection_trace=[]
    for category in order:
        matches=project_map.matching_files(pid,snapshot_id,query,categories=[category],limit=160)
        ranked=[row['relative_path'] for row in matches if row['relative_path'] in map_by_path]
        if not ranked:
            ranked=[path for path in own if category in map_by_path[path]['category'].split(',')]
        for row in matches:retrieval_rows[row['relative_path']]=row
        # Relevance order is owned by the shared retriever. Path heuristics are
        # used only for an explicitly disclosed no-hit category fallback.
        ranked=list(dict.fromkeys(ranked)) if matches else sorted(dict.fromkeys(ranked),key=lambda p:_rank(p,query))
        by_category[category]=ranked
    for category in order:
        candidate=next(iter(by_category[category]),None)
        if candidate and candidate not in selected:
            selected.append(candidate)
            selection_trace.append({'path':candidate,'reason':'question_role_coverage','question_id':category,
                                    'matched':candidate in retrieval_rows})
    if section['kind'] in {'requirements','system_design','implementation','results'}:
        for row in project_map.matching_files(pid,snapshot_id,query,limit=100):
            if row['relative_path'] in own:retrieval_rows[row['relative_path']]=row
        additional=sorted(retrieval_rows,key=lambda path:(-retrieval_rows[path].get('retrieval_score',0),_rank(path,query)))
    else:
        additional=list(dict.fromkeys(path for category in order for path in by_category[category][1:]))
    file_budget=max(len(selected),min(max_observations,max(6,max_bytes//3000)))
    for candidate in additional:
        if len(selected)>=file_budget:break
        if candidate not in selected:
            selected.append(candidate);selection_trace.append({'path':candidate,'reason':'relevance_within_read_budget',
                'channel_ranks':retrieval_rows.get(candidate,{}).get('channel_ranks',{})})
    if not selected:selected=sorted(own,key=lambda p:_rank(p,query))[:6]
    # Follow actual resolved import paths for selected application entries.
    follow=[path for path in selected if categories(path)!=['tests']]
    if follow:
        marks=','.join('?' for _ in follow)
        dependencies=db.rows('SELECT DISTINCT target.relative_path FROM code_edges e '
            'JOIN code_units source ON source.id=e.from_unit_id JOIN code_units target ON target.id=e.to_unit_id '
            'WHERE e.snapshot_id=? AND e.relation=\'imports\' AND source.relative_path IN ('+marks+') '
            'ORDER BY target.relative_path',[snapshot_id,*follow])
        selected.extend(row['relative_path'] for row in dependencies if row['relative_path'] in own
                        and row['relative_path'] not in selected)
    chapter=None;items=[];readings=[];gaps=[];used=0;seen=set()
    if section.get('kind') in {'requirements','system_design','implementation','results'}:
        from .chapter_materials import collect as collect_structures
        chapter,items=collect_structures(pid,snapshot_id,section,own,query,existing,
                                        max_bytes=max_bytes//2,max_ranges=max(0,min(14,max_observations-6)))
        used=chapter['coverage']['read_bytes']
        for row in chapter['readings']:
            labels=set(categories(row['path']))
            for lane,label in (('database_tables','data'),('frontend_pages','entry'),('api_routes','entry'),('test_cases','tests')):
                if any(row['evidence_id'] in item['evidence_ids'] for item in chapter[lane]):labels.add(label)
            readings.append({**row,'categories':sorted(labels)})
            seen.add((row['path'],row['line_start'],row['line_end']))
    existing_by_range={}
    for item in existing:
        if item['origin_type']=='code' and item['origin_id']==snapshot_id:
            locator=item.get('locator') or db.loads(item.get('locator_json'),{})
            existing_by_range[(locator.get('path'),locator.get('line_start'),locator.get('line_end'))]=item
            observed=item.get('payload',{})
            if observed.get('path') and observed.get('line_start') and observed.get('line_end'):
                existing_by_range[(observed['path'],observed['line_start'],observed['line_end'])]=item
    for path in selected:
        file_unit=db.one("SELECT line_end FROM code_units WHERE snapshot_id=? AND relative_path=? AND kind='file' LIMIT 1",(snapshot_id,path))
        end=file_unit['line_end'] if file_unit else 90
        # A file head gives imports and setup; a complete named unit below it
        # provides behavior. Neither range implies the entire file was read.
        head_end=20 if 'configuration' in categories(path) else 35 if 'overview' in categories(path) else 70
        units=db.rows("SELECT kind,line_start,line_end,symbol FROM code_units WHERE snapshot_id=? AND relative_path=? AND kind IN ('function','contract','class','variable') ORDER BY line_start LIMIT 400",(snapshot_id,path))
        ranges,unread=implementation_ranges(units,query,end,head_end,
            section.get('kind') in ('implementation','system_design') and not set(categories(path))&{'overview','configuration'})
        matched=retrieval_rows.get(path,{}).get('matched_ranges',[])
        # Direct matches take priority over arbitrary file heads or the first
        # symbol, including matches far beyond the old 330-line ceiling.
        requests=[*matched,*[{'line_start':a,'line_end':b} for a,b in ranges]]
        gaps.extend({'path':path,**gap} for gap in unread)
        for request in requests:
            start,stop=request['line_start'],request['line_end']
            if len(items)>=max_observations or used>=max_bytes:
                gaps.append({'path':path,'line_start':start,'line_end':stop,'code':'READ_BUDGET_EXHAUSTED',
                    'reason':'本轮容量未覆盖此范围，不能视作已读','next_action':'按此范围继续补读'});break
            if request.get('char_start') is not None:
                raws=[repository.read(pid,snapshot_id,path,start,stop,True,
                    char_start=request['char_start'],char_end=request['char_end'])]
            else:raws=repository.read_chunks(pid,snapshot_id,path,start,stop,True)
            for raw in raws:
                key=(path,raw['char_start'],raw['char_end'])
                if key in seen or any(r['path']==path and r.get('char_start',-1)<=raw['char_start'] and
                    r.get('char_end',-1)>=raw['char_end'] for r in readings):continue
                seen.add(key);size=len(raw['text'].encode('utf-8'))
                if not raw['text'].strip():continue
                if used+size>max_bytes or len(items)>=max_observations:
                    gaps.append({'path':path,'line_start':raw['line_start'],'line_end':raw['line_end'],
                        'char_start':raw['char_start'],'char_end':raw['char_end'],'code':'READ_BUDGET_EXHAUSTED',
                        'reason':'项目取证预算未覆盖此范围，不能视作已读'});continue
                from .project_retrieval import observe
                prior=existing_by_range.get((path,raw['line_start'],raw['line_end']))
                item,receipt=observe(pid,snapshot_id,path,raw,existing=[prior] if prior else ())
                if item['id'] not in {value['id'] for value in items}:items.append(item);used+=size
                if item['id'] not in {value['evidence_id'] for value in readings}:
                    readings.append({**receipt,'categories':categories(path)})
        if len(items)>=max_observations:break
    questions=[];required=list(chapter['required_evidence_ids']) if chapter else []
    for category in order:
        ids=[row['evidence_id'] for row in readings if category in row['categories']]
        if ids and (section['kind']!='literature' or section.get('evidence_policy',{}).get('code_required')):required.append(ids[0])
        questions.append({'id':category,'question':QUESTIONS[category],'evidence_ids':list(dict.fromkeys(ids)),
                          'status':'read_for_analysis' if ids else 'not_read_or_not_present',
                          'support':'not_assessed'})
    unclassified=[row['evidence_id'] for row in readings if not row['categories']]
    if unclassified and section['kind'] in {'requirements','system_design','implementation','results','body'}:
        questions.append({'id':'unclassified_source','question':'这些实际读取但尚未分类的源码包含哪些机制、条件与未决范围？',
            'evidence_ids':list(dict.fromkeys(unclassified)),'status':'read_for_analysis','support':'not_assessed'})
        required.append(unclassified[0])
    map_state=project_map.overview(pid,snapshot_id)
    dossier={'schema':VERSION,'snapshot_id':snapshot_id,'readings':[compact_reading(row) for row in readings],'questions':questions,
             'source_binding_kind':'diagnostic_frozen_copy' if diagnostic_source else 'bound_repository',
             'source_identity':{'source_kind':source['source_kind']},
             'project_map':{key:map_state[key] for key in ('version','file_count')},
             'candidate_files':list(dict.fromkeys([*selected,*[path for category in order for path in by_category[category][:8]]]))[:100],
             'required_evidence_ids':list(dict.fromkeys(required)),
             'gaps':gaps,'coverage':{'repository_files':len(paths),'read_files':len({r['path'] for r in readings}),
                                  'read_ranges':len(readings),'read_bytes':used,'complete_repository_read':False},
             'policy':'这是实际阅读登记和调查问题，不是已证实的项目说明。文件名、目录与静态依赖只作导航；必须依据所附原文解释角色、流程、状态与约束，未覆盖问题保留缺口。'}
    if chapter and any(chapter[lane] for lane in ('database_tables','frontend_pages','api_routes','test_cases')):
        dossier['chapter_materials']=chapter
        dossier['candidate_files']=list(dict.fromkeys([*chapter['candidate_files'],*dossier['candidate_files']]))[:100]
        dossier['gaps'].extend(chapter['gaps'])
    dossier['capability_catalogue']=_capability_view(pid,snapshot_id,query,section)
    from .project_retrieval import save_trace,plan as query_plan
    save_trace(pid,snapshot_id,query,{
        'query_plan':query_plan(query),'selection':selection_trace,
        'readings':[{key:row.get(key) for key in ('path','evidence_id','line_start','line_end','char_start','char_end','reading_receipt_id')} for row in readings],
        'gaps':gaps,'coverage':dossier['coverage']},section.get('id'))
    # A trace receipt has a unique run ID; it is never part of the immutable
    # evidence/cache identity for an otherwise identical preparation.
    dossier['hash']=digest({key:value for key,value in dossier.items() if key!='retrieval_trace_id'})
    return dossier,items


def available(dossier,ids):
    """A packed request may never cite an omitted observation as supplied."""
    value=deepcopy(dossier);allowed=set(ids)
    value['readings']=[row for row in value['readings'] if row['evidence_id'] in allowed]
    if 'document_evidence_ids' in value:
        value['document_evidence_ids']=[eid for eid in value['document_evidence_ids'] if eid in allowed]
    for row in value['questions']:
        row['evidence_ids']=[eid for eid in row['evidence_ids'] if eid in allowed]
        if not row['evidence_ids']:row['status']='not_supplied'
    value['required_evidence_ids']=[eid for eid in value['required_evidence_ids'] if eid in allowed]
    value['coverage']['supplied_ranges']=len(value['readings'])
    value.pop('hash',None);value['hash']=digest({key:item for key,item in value.items() if key!='retrieval_trace_id'})
    return value
