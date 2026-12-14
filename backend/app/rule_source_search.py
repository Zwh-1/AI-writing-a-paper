"""Intent-aware local guidance retrieval with immutable original-page diversity."""
import re
from collections import defaultdict
from . import db
from .rule_document_profiles import profile
VERSION='rule.source.search.v2-filtered-claims'
def query_spec(query):
    from .rule_query import lex,parse,positive_terms
    formats=[];sites=[];kept=[]
    tokens=lex(query);skip=set()
    for index,token in enumerate(tokens):
        if index in skip:continue
        field='filetype' if token.startswith('filetype:') else 'site' if token.startswith('site:') else None
        if field:
            if (kept and kept[-1]=='OR') or (index+1<len(tokens) and tokens[index+1]=='OR'):
                raise __import__('fastapi').HTTPException(422,'文件类型或站点筛选请用空格或AND连接，不能与正文混用OR')
            (formats if field=='filetype' else sites).append(token.split(':',1)[1])
            if kept and kept[-1]=='AND':kept.pop()
            if index+1<len(tokens) and tokens[index+1]=='AND':skip.add(index+1)
        else:kept.append(token)
    clean=' '.join(kept)
    lesson=bool(re.search(r'布尔|运算符|^\s*(?:AND|OR|NOT)(?:\s+(?:AND|OR|NOT)){1,}',clean))
    try:ast=parse(clean)
    except __import__('fastapi').HTTPException:
        if not lesson:raise
        ast=None
    if ast:lesson=False
    lexical=' '.join(positive_terms(ast)) if ast else clean
    kind='literature_assignment' if re.search(r'独立.*综述|综述作业',lexical) else 'proposal' if '开题' in lexical else 'graduation_thesis' if '毕业论文' in lexical else None
    intent='format' if re.search('字体|行距|字号|三线表|页边距|页眉|页码|续表|上标',lexical) else 'research' if re.search('检索|下载|筛选|AND| OR | NOT ',lexical) else 'guidance'
    return {'schema':VERSION,'query':query,'lexical_query':lexical,'document_kind':kind,'intent':intent,'boolean_ast':ast,
        'operator_lesson':lesson,'topic':'testing' if re.search('测试|实测',lexical) else None,'required_groups':[],'excluded':[],
        'phrases':[] if ast else [t[1:-1] for t in kept if t.startswith('"') and t.endswith('"')],
        'filetypes':formats,'sites':sites,'literal_source_policy':'originals_before_derived_navigation','filters_applied_before_lexical_limit':True}

def semantic_candidates(pid,query,files,limit,remote,*,rules_only=False,file_ids=None):
    """Use the configured local engine; neither install models nor build an index."""
    from . import retrieval,model_install,material_policy,security
    cfg=retrieval.config(pid)
    trace={'mode':'keyword','external_requests':False,'dense_status':'disabled','warnings':[]}
    if not cfg['enabled']:return [],trace
    if not model_install.status(cfg['model'])['ready']:
        trace.update(dense_status='model_not_ready',warnings=['本地语义模型尚未就绪，规范检索使用原文关键词'])
        return [],trace
    allowed=[]
    for file in files.values():
        if not file.get('active') or (file_ids is not None and file['id'] not in file_ids):continue
        if rules_only and file['role']!='rules':continue
        if not material_policy.source_context(file,'guidance')['allowed_for_intent']:continue
        if remote and not security.file_allows_remote(file['id'],pid):continue
        allowed.append(file['id'])
    if not allowed:
        trace['dense_status']='no_eligible_materials'
        return [],trace
    rows=[];stages=[]
    # Scope before either candidate pool is truncated. The shared engine accepts
    # at most 100 file handles per call; the query vector is reused across groups.
    for start in range(0,len(allowed),100):
        try:
            result=retrieval.hybrid(pid,query,'all',limit,remote=remote,file_ids=allowed[start:start+100])
        except (ValueError,RuntimeError,ImportError) as error:
            trace['warnings'].append(str(error));continue
        permitted=set(allowed[start:start+100])
        rows.extend(row for row in result['items'] if row['file_id'] in permitted)
        stages.append(result.get('pipeline',{}))
        trace['warnings'].extend(result.get('warnings',[]))
    trace.update(mode='local_hybrid' if rows else 'keyword',dense_status='completed' if rows else 'unavailable',stages=stages)
    return rows,trace

def search(pid,query,limit=12,remote=False,*,rules_only=False,file_ids=None):
    from .parsers import keyword_search,tokens
    from .search_query import validate,file_scope
    query=validate(query,limit);file_ids=file_scope(pid,file_ids)
    if file_ids==[]:return []
    spec=query_spec(query)
    lexical=spec['lexical_query']
    candidates=keyword_search(pid,lexical,'all',min(100,max(40,int(limit)*6)),remote,file_ids=file_ids,_raw=True,_include_tokens=True,_rule_sources_only=rules_only,_guidance_sources_only=not rules_only,_source_spec=spec,_include_titles=True)
    files={f['id']:f for f in db.rows('SELECT f.*,sp.kind AS source_kind FROM files f LEFT JOIN file_source_profiles sp ON sp.file_id=f.id WHERE f.project_id=? AND f.active=1',(pid,))}
    semantic,search_pipeline=semantic_candidates(pid,lexical,files,min(100,max(40,int(limit)*6)),remote,rules_only=rules_only,file_ids=file_ids)
    by_id={row['id']:dict(row) for row in candidates}
    if semantic:
        from .document_observations import current_source_sql
        current={row['id']:row for row in db.rows(
            'SELECT s.*,f.name,f.role,f.egress,f.extension,p.page_number,p.title AS page_title,p.review_state '
            'FROM sources s JOIN files f ON f.id=s.file_id LEFT JOIN pages p ON p.id=s.page_id '
            'WHERE f.project_id=? AND f.active=1 AND s.id IN (SELECT value FROM json_each(?)) AND '+current_source_sql(),
            (pid,db.dumps([row['id'] for row in semantic])))}
        for rank,row in enumerate(semantic,1):
            fresh=current.get(row['id'])
            if not fresh:continue
            previous=by_id.get(row['id'],{})
            by_id[row['id']]={**previous,**row,**fresh,'semantic_candidate_rank':rank}
    candidates=list(by_id.values())
    decisions=db.setting('rule_document_profiles:'+pid,{})
    terms=set(tokens(lexical).split());groups=defaultdict(list)
    def has_group(text,term):
        # OR explicitly expands a group, AND joins required groups.
        return any(part.strip().strip('"').casefold() in text for part in re.split(r'\bOR\b',term) if part.strip())
    for row in candidates:
        file=files.get(row['file_id'])
        if not file or row.get('review_state')=='not_applicable':continue
        if rules_only and file['role']!='rules':continue
        if spec['filetypes'] and file['extension'].lstrip('.').lower() not in [s.lower() for s in spec['filetypes']]:continue
        text=row['text'].casefold()
        if spec['boolean_ast']:
            from .rule_query import matches
            if not matches(spec['boolean_ast'],row['text']):continue
        if any(e.casefold() in text for e in spec['excluded']):continue
        if spec['required_groups'] and not all(has_group(text,g) for g in spec['required_groups']):continue
        if spec['phrases'] and not all(p.casefold() in text for p in spec['phrases']):continue
        if spec['sites'] and not any(site.casefold() in text for site in spec['sites']):continue
        prof=profile({**file,'source_file':file['name'],'file_id':file['id'],'file_sha256':file['sha256'],'page_text':row['text']},decisions.get(file['id']))
        derived=bool(re.search(r'重读整理|自动整理|规则汇总',file['name'])) or file.get('source_kind') in {'generated_summary','generated_note'}
        matched=len(terms & set((row.get('indexed_tokens') or tokens(row['text'])).split()))/max(1,len(terms))
        specificity=matched*100
        purpose=20 if spec['document_kind'] and prof['document_kind']==spec['document_kind'] else -15 if spec['document_kind'] and prof['document_kind']!=spec['document_kind'] else 0
        # A handbook citation remains pending identity; boost relevance, never invent authority.
        cited=8 if '指导手册' in row['text'] or prof['reference_chain'] else 0
        navigation=len(re.findall(r'(?m)^\s*\d+(?:\.\d+){1,}\s*[^\n]+',row['text']))>=3 or len(re.findall(r'(?:\t|\.{3,}|…{2,})\s*\d{1,3}',row['text']))>=3
        topic=25 if spec['topic']=='testing' and re.search('实验设计与结果分析|系统测试',file['name']) else 0
        locator=db.loads(row.get('locator'),{})
        unverified=row['method'] in {'windows_ocr','unverified_image_transcript','visual_transcription'} or locator.get('extraction_origin') in {'windows_ocr','unverified_image_transcript','visual_transcription'}
        definition=15 if '用例图' in query and re.search(r'Use Case Diagram|用例图.{0,30}需求分析阶段',row['text']) else 0
        density=min(5,250/max(50,len(row['text'])))
        semantic_boost=20/(row['semantic_candidate_rank']+1) if row.get('semantic_candidate_rank') else 0
        score=specificity+purpose+cited+topic+density+definition+semantic_boost-(35 if derived else 0)-(35 if navigation else 0)-(20 if unverified else 0)
        row.pop('indexed_tokens',None)
        row={**row,'guidance_score':round(score,5),'document_profile':prof,'query_spec':spec,'retrieval_pipeline':search_pipeline,
            'originality':'derived_navigation' if derived else 'original','authority_status':prof['identity_status'],
            'ranking_basis':{'term_coverage':matched,'purpose':purpose,'originality_penalty':35 if derived else 0,'cited_source':cited,'navigation_penalty':35 if navigation else 0,'topic':topic,'locality':density,'object_definition':definition,'unverified_penalty':20 if unverified else 0,'local_semantic_boost':semantic_boost}}
        # Collapse repeated observations of the same text, never different claims on a page.
        literal=re.sub(r'\s+','',row['text'])
        groups[(file['sha256'],row.get('page_number'),literal)].append(row)
    results=[]
    for key,values in groups.items():
        values.sort(key=lambda r:(-r['guidance_score'],r['method'] in {'windows_ocr','document_rule_context'},-len(r['text']),r['id']))
        best=values[0];best['related_observations']=[{'source_id':r['id'],'method':r['method'],'characters':len(r['text'])} for r in values[1:]]
        best['evidence_cluster']={'file_sha256':key[0],'page':key[1],'observation_count':len(values),'same_page_is_not_same_claim':True}
        results.append(best)
    results.sort(key=lambda r:(-r['guidance_score'],r['id']))
    chosen=[];counts={}
    while results and len(chosen)<limit:
        index=max(range(len(results)),key=lambda i:((results[i]['guidance_score']+100)/(1+.25*counts.get(results[i]['file_id'],0)),-i))
        item=results.pop(index);chosen.append(item);counts[item['file_id']]=counts.get(item['file_id'],0)+1
    return chosen
