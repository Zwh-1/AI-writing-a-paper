"""Conservative, source-preserving rule compilation and explicit object routing."""
from copy import deepcopy
import hashlib
import re
from . import db
from .rule_registry import canonical, OPERATIONS
VERSION='rules.semantic.v2'
FROZEN_VERSIONS={'rules.semantic.v1',VERSION}

def digest(value):return hashlib.sha256(db.dumps(value).encode()).hexdigest()
def decoded(value,default):return db.loads(value,default) if isinstance(value,str) else value if value is not None else default

def authority_anchor(source):return 'anchor:'+digest([source.get('file_id'),source.get('page_id'),source.get('text')])

def authority_override(overrides,source,rule=None):
    if rule:
        key='rule-anchor:'+digest([source.get('file_id'),source.get('page_id'),rule.get('statement')])
        value=overrides.get('rule:'+str(rule.get('id'))) or overrides.get(key)
        if value:return value.get('authority') if isinstance(value,dict) else value
    value=overrides.get(source.get('id')) or overrides.get(authority_anchor(source))
    return value.get('authority') if isinstance(value,dict) else value


from .rule_snapshot import read_snapshot

@read_snapshot()
def source_contexts(pid,items):
    dependency_ids={b.get('source_id') for r in items for b in ((r.get('semantics') or {}).get('context_bindings') or (r.get('semantic_override') or {}).get('context_bindings',[])) if b.get('source_id')}
    dependency_ids|={r['semantics']['context']['source_id'] for r in items if ((r.get('semantics') or {}).get('context') or {}).get('source_id')}
    ids=sorted({r.get('source_id') for r in items if r.get('source_id')}|dependency_ids)
    if not ids:return {}
    result={};authority=db.setting('rule_source_policy:'+pid,{});source_authorities=db.setting('rule_source_authority:'+pid,{})
    superseded=db.setting('document_observation_supersessions',{})
    profile_decisions=db.setting('rule_document_profiles:'+pid,{})
    for offset in range(0,len(ids),400):
        batch=ids[offset:offset+400];marks=','.join('?' for _ in batch)
        rows=db.rows("SELECT s.*,f.project_id,f.sha256 AS file_sha256,f.name AS source_file,f.active,f.role,f.egress,f.status,p.text AS page_text,p.images,p.notes,p.review_state,p.page_number,sp.kind AS source_kind FROM sources s JOIN files f ON f.id=s.file_id LEFT JOIN pages p ON p.id=s.page_id LEFT JOIN file_source_profiles sp ON sp.file_id=f.id WHERE f.project_id=? AND s.id IN ("+marks+")",(pid,*batch))
        for source in rows:
            source['authority']=authority_override(source_authorities,source) or authority.get(source['file_id'],'course')
            source['_authority_decisions']={k:v for k,v in source_authorities.items() if isinstance(v,dict) and (v.get('source_id')==source['id'] or (v.get('file_id')==source['file_id'] and v.get('page_id')==source.get('page_id')))}
            from .rule_document_profiles import profile
            decision=profile_decisions.get(source['file_id'])
            source['document_profile']=profile(source,decision)
            source['superseded']=source['id'] in superseded
            source['context_hash']=context_hash(source)
            if decision:source['context_hash']=digest([source['context_hash'],decision])
            result[source['id']]=source
    if any('school_rule_release_id' in str(s.get('locator','')) for s in result.values()):
        from .school_rule_library import attach_scope
        attach_scope(pid,result)
    from .knowledge_service import excluded_source_ids
    excluded=excluded_source_ids(pid,list(result.values()))
    for source in result.values():source['_unit_excluded']=source['id'] in excluded
    return result

def context_hash(source):
    return digest({key:source.get(key) for key in ('id','file_id','file_sha256','text','method','locator','page_id','page_text','images','notes','review_state','source_kind','authority','_authority_decisions','active','role','egress','status','superseded')})

def source_issue(rule,source):
    if not rule.get('source_id'):return None
    if not source:return '规则原文不存在或不属于当前项目'
    if 'school_rule_release_id' in str(source.get('locator','')):
        from .school_rule_library import release_issue
        issue=release_issue(source)
        if issue:return issue
    if not source.get('active') or source.get('role')!='rules' or source.get('status')!='ready':return '规则来源已停用、用途改变或尚未就绪'
    bindings=(rule.get('semantics') or {}).get('context_bindings') or (rule.get('semantic_override') or {}).get('context_bindings',[])
    if bindings:
        dependencies=source_contexts(source['project_id'],[{'source_id':b['source_id']} for b in bindings])
        for binding in bindings:
            current=dependencies.get(binding['source_id'])
            if current and not __import__('app.security',fromlist=['file_allows_remote']).file_allows_remote(current['file_id'],source['project_id']):return '必要上下文的外发权限已撤回'
            if not current or current['context_hash']!=binding['context_hash'] or current.get('_unit_excluded'):return '所绑定的必要上下文已变化或撤回，请重新核对'
    if source.get('_unit_excluded'):return '规则所依赖的原文单元已明确排除'
    if source.get('review_state')=='not_applicable' or source.get('superseded'):return '规则来源页或原文已明确撤回'
    frozen_profile=(rule.get('semantics') or {}).get('document_profile')
    if (rule.get('semantics') or {}).get('schema')==VERSION and frozen_profile and source.get('document_profile') and frozen_profile['hash']!=source['document_profile']['hash']:return '原件文档用途或身份已变化，请重新核对并发布'
    if rule.get('source_context_hash') and rule['source_context_hash']!=source['context_hash']:return '规则来源上下文已变化，请重新核对并发布'
    return None

def raw_revision(rule,conditions=None):
    if conditions is None:
        stored=db.one('SELECT expression FROM rule_conditions WHERE rule_id=?',(rule['id'],))
        conditions=db.loads(stored['expression'],{}) if stored else {}
    fields={k:rule.get(k) for k in ('id','statement','state','modality','scope','category','source_id','checker','value','operations','rule_key','decision_note')}
    fields['value']=decoded(fields['value'],None);fields['operations']=decoded(fields['operations'],[])
    return digest([fields,conditions])


def semantic_basis_revision(rule,conditions=None):
    return raw_revision({**rule,'state':None,'decision_note':None},conditions)

_UNSET=object()
def revision(rule,conditions=None,*,adoption=_UNSET,authorities=_UNSET,file_policy=_UNSET,source=_UNSET):
    pid=rule.get('project_id')
    if adoption is _UNSET:adoption=db.setting('rule_semantic_override:'+str(pid)+':'+rule['id'])
    if authorities is _UNSET:authorities=db.setting('rule_source_authority:'+str(pid),{})
    if file_policy is _UNSET:file_policy=db.setting('rule_source_policy:'+str(pid),{})
    if source is _UNSET:source=source_contexts(pid,[rule]).get(rule.get('source_id')) if rule.get('source_id') else None
    source=source or {}
    selected=authorities.get('rule:'+rule['id']) or authorities.get('rule-anchor:'+digest([source.get('file_id'),source.get('page_id'),rule.get('statement')])) or authorities.get(source.get('id')) or authorities.get(authority_anchor(source))
    return digest([raw_revision(rule,conditions),adoption,selected,file_policy.get(source.get('file_id'),'course') if rule.get('source_id') else 'author',source.get('context_hash'),source.get('document_profile',{}).get('hash')])


def spans(text):
    """Every delivery fragment is a literal slice; examples stay in the source."""
    result=[]
    for match in re.finditer(r'[^\n。；;]+[。；;]?',text):
        raw=match.group();cut=re.search(r'示例[：:]|常用句式[：:]|格式参考[：:]',raw)
        if cut:raw=raw[:cut.start()]
        if not raw.strip():continue
        start=match.start()+len(raw)-len(raw.lstrip());literal=raw.strip()
        result.append({'text':literal,'char_start':start,'char_end':start+len(literal)})
    return result

def compile_rule(rule,source=None,*,force=False):
    if not force and isinstance(rule.get('semantics'),dict) and rule['semantics'].get('schema') in FROZEN_VERSIONS:return deepcopy(rule['semantics'])
    if not force and source and 'school_rule_contract' in str(source.get('locator','')):
        from .school_rule_library import imported_semantics
        imported=imported_semantics(rule,source)
        if imported is not None:return imported
    text=rule.get('statement','');scope=canonical(rule.get('scope','global'))
    note=decoded(rule.get('conditions'),{}).get('scope_note','')
    operations=list(decoded(rule.get('operations'),list(OPERATIONS)))
    value={'schema':VERSION,'kind':'constraint','document_kind':'graduation_thesis','stages':['compose','review','plan','format','export'],
           'target':'section','chapter_kinds':[] if scope=='global' else [scope], 'operations':operations,
           'category':rule.get('category','content'),'aggregation':decoded(rule.get('conditions'),{}).get('aggregation','each_section'),
           'confidence':'literal_host_routing','requires_source_review':False,'original_scope':scope}
    value['authority']=authority_override((source or {}).get('_authority_decisions',{}),source or {},rule) or (source or {}).get('authority','author' if not rule.get('source_id') else 'course')
    author=not rule.get('source_id')
    if (source or {}).get('source_file','').startswith('MCP规则候选-') and rule.get('state')!='confirmed':value.update(kind='unresolved_context',requires_source_review=True)
    if value['authority']=='reference':value.update(kind='reference',stages=['research'],target='research_process')
    if re.search(r'这篇综述|整篇综述|综述的每个部分|说明综述目的',text):value.update(document_kind='literature_assignment',target='literature_assignment')
    if '开题报告' in text:
        value.update(document_kind='proposal',target='proposal',stages=['plan','compose','review','export'])
    workflow=re.search(r'建议点击篇名|点开高级搜索|安装插件|按主题建立文件夹|文件名建议|统一保存管理|统一存储为PDF|优先\s*PDF|检索并阅读往年|文献检索仍需自己动手|快速判断文献价值|点开每篇文献的摘要',text,re.I)
    source_title=(source or {}).get('source_file','')
    if workflow or re.search(r'文献检索基础|检索策略|关键词分析',source_title) and re.search(r'检索|搜索|关键词|筛选|下载|数据库|期刊|指标|借助谷歌',text):value.update(kind='workflow',stages=['research'],target='research_process')
    if re.search(r'查重|aigc.{0,8}(?:率|检测)|(?:提交前|定稿前|答辩前).{0,12}(?:通读|检查|核对)',text,re.I):value.update(kind='workflow',stages=['review','export'],target='document',aggregation='document',check_scope='document')
    if re.search(r'学生选题|学生提交|学生申请答辩|指导过程记录',text):value.update(kind='workflow',stages=['project_setup','plan','export'],target='document',aggregation='document',check_scope='document')
    if scope=='global' and re.search(r'一人一题|培养目标|目标动词|一个题目通常|基于【核心技术】|选题必须结合|选题.*能力|技术必须是你|场景必须|场景最好|课程项目或实习|开发所需工具|文件名建议|统一是阿拉伯数字',text):
        value.update(stages=['project_setup','plan'],target='project_or_title')
    if re.search(r'四个层次|四个核心组成|五要素|这几个|这两个|以下常见|参照这张|此类案例|这条链条|这条主线',text) or text.strip() in {'建议用插入','取消首行缩进','同样分类阐述','可以借助ai'}:
        context=(source or {}).get('text') or (source or {}).get('page_text') or ''
        from .rule_document_profiles import list_dependencies
        dependencies=list_dependencies(text,context)
        value['requires_source_review']=not bool(dependencies and all(d['resolved'] for d in dependencies))
        if context:value['context']={'text':context,'source_id':rule.get('source_id'),'context_hash':(source or {}).get('context_hash'),'role':'interpretation_only_not_current_project_evidence'}
        if text.strip()=='同样分类阐述':value['requires_source_review']=True
        if value['requires_source_review'] and not author:value.update(kind='unresolved_context',stages=['research','plan'])
        if text.strip()=='可以借助ai':value.update(kind='workflow',stages=['research'],target='research_process')
        if text.strip()=='建议用插入':value.update(kind='workflow',stages=['format'],target='figure_layout',category='format')
    if not author and rule.get('state')=='machine_verified':
        if re.search(r'^功能需求\s*≠|^非功能需求|^需求分析[：:]|为什么论文要写[“"\']?系统分析',text):value['chapter_kinds']=['requirements']
        if re.search(r'^🔧\s*技术可行性|^💰\s*经济可行性|^👥\s*操作可行性',text):value['chapter_kinds']=['requirements']
        if scope=='conclusion' and '测试结果' in text and re.search(r'分析|呈现|验证对应功能|正确的分析逻辑',text):value['chapter_kinds']=['testing']
        if '相关技术介绍写作模板' in text:value['chapter_kinds']=['methodology']
    layout=rule.get('category')=='format' or rule.get('checker')=='format_value' or re.search(r'正文.{0,30}(?:宋体|黑体|楷体|字号|号|行距)|页眉|页码|行间距|首行缩进|图片[\s\S]{0,5}图名[\s\S]{0,20}居中|摘要不上目录|二级标题.*目录|新章节.{0,5}另起|全文文字颜色',text)
    if layout:
        value.update(target='document_layout',category='format',stages=['format','export','review'])
        if '图片' in text or '图名' in text:value['target']='figure_layout'
        if '表格' in text or '表内' in text:value['target']='table_layout'
        if text.strip()=='取消首行缩进' and re.search(r'图片|图名',((source or {}).get('text') or (source or {}).get('page_text') or '')):
            value.update(target='figure_layout',requires_source_review=False,kind='constraint',format_properties={'caption':{'first_line_chars':0}})
        if re.search(r'图片[\s\S]{0,5}图名[\s\S]{0,20}居中',text):value['format_properties']={'caption':{'alignment':'center'}}
    if re.search(r'表注|表下注',text):value.update(target='table_note',stages=['compose','review','format','export'])
    if ('关键词' in text or 'Keywords' in text) and value['kind']!='workflow':
        value['target']='keywords'
        if scope=='global':
            bilingual=bool(re.search(r'中[、/和与及]?英文|中文[\s\S]{0,30}英文|英文[\s\S]{0,30}中文',text))
            value['chapter_kinds']=['abstract','abstract_en'] if bilingual else ['abstract_en'] if re.search(r'英文(?:摘要|关键词)|Keywords',text) else ['abstract'] if re.search(r'中文(?:摘要|关键词)',text) else ['abstract','abstract_en']
    if scope=='global' and re.search(r'论文各章之间|从第一页到最后|需求分析必须先于|系统设计必须先于|系统实现必须先于|测试先于总结',text):value.update(target='document',aggregation='document',check_scope='document')
    if re.search(r'全文.{0,12}(?:总字数|字数)|总字数',text) and rule.get('checker') in {'word_min','word_max','word_range'}:value.update(aggregation='document',target='document',check_scope='document')
    if rule.get('checker') in ('reference_min','reference_foreign_min','reference_recent','reference_foreign_ratio','required_sections','section_order'):value.update(target='document',aggregation='document',check_scope='document')
    fragments=spans(text)
    if re.search(r'^✅\s*拆分为\d+个',text):value.update(kind='example',stages=['research','plan'],requires_source_review=True)
    if re.search(r'示例[：:]|常用句式|格式参考|万能模板|直接套用',text):
        value['example_boundary']='examples_are_not_requirements_or_current_project_facts'
        fragments=[f for f in fragments if not re.search(r'写作模板|常用句式|格式参考|万能模板|直接套用|^\s*[0-9]+\s*$',f['text'])]
        if not fragments:value.update(kind='example',stages=['research'])
    value['obligations']=[{'id':digest([rule.get('source_id') or 'author:'+str(rule.get('id')),text,f['char_start'],f['char_end'],value['target'],rule.get('modality'),scope,rule.get('conditions',{})])[:24],
        'parent_rule_id':rule.get('id'),'statement':f['text'],'source_span':{'char_start':f['char_start'],'char_end':f['char_end']},
        'target':value['target'],'modality':rule.get('modality'),'conditions':deepcopy(decoded(rule.get('conditions'),{}))} for f in fragments]
    if rule.get('checker','manual')=='manual' and value['kind']=='constraint' and value['category']!='format' and not value.get('example_boundary') and not re.search(r'约|左右|通常|建议|大致|一般|原则上',text):
        from .rule_engine import infer
        inferred=infer(text,scope)
        if inferred['checker']!='manual':value['compiled_check']={'checker':inferred['checker'],'value':inferred['value'],'rule_key':inferred['rule_key'],'method':'literal_constraint_compiler','source_rule_id':rule.get('id')}
    from .rule_document_profiles import enrich
    value=enrich(value,rule,source)
    if value['kind']=='constraint' and value['category']!='format':
        from .rule_typed_constraints import checks as typed_checks
        quantities=typed_checks(text)
        if len(quantities)>1:
            value['compiled_checks']=quantities;value.update(aggregation='document',target='document',check_scope='document')
    override=rule.get('semantic_override')
    if isinstance(override,dict):
        for key in ('document_kind','stages','target','chapter_kinds','operations','aggregation'):
            if key in override:value[key]=deepcopy(override[key])
        value['adoption_decision']={k:override.get(k) for k in ('reason','reviewed_at','basis_revision')}
    for child in value['obligations']:
        child['target']=value['target']
        child['id']=digest([rule.get('source_id') or 'author:'+str(rule.get('id')),text,child['source_span'],value['target'],rule.get('modality'),value['chapter_kinds'],value['operations'],value['aggregation']])[:24]
    if value['aggregation']=='document':value.update(target='document',check_scope='document')
    value['counting_method']='documents.counts.total' if rule.get('checker') in ('word_min','word_max','word_range') or value.get('compiled_check',{}).get('checker') in ('word_min','word_max','word_range') else None
    if 'polish' in value['operations'] and value['kind']=='constraint':value['polish_action']='preserve_existing_or_report'
    origin=decoded((source or {}).get('locator'),{}).get('extraction_origin') or (source or {}).get('method')
    if origin in {'windows_ocr','unverified_image_transcript','visual_transcription'} and (source or {}).get('method')!='assistant_visual_excerpt':value.update(kind='unverified_observation',requires_source_review=True)
    if isinstance(override,dict) and override.get('context_bindings') and value['kind']!='unverified_observation':
        value['context_bindings']=deepcopy(override['context_bindings']);value['requires_source_review']=False
        value['context_dependencies']=[{'kind':'explicit_source_binding','resolved':True,'source_ids':[b['source_id'] for b in override['context_bindings']]}]
        if value['kind']=='unresolved_context':value.update(kind='constraint',stages=override.get('stages',['compose','review','plan']))
    value['hash']=digest(value)
    return value

def effective(rule,semantics):
    result={**deepcopy(rule),'semantics':deepcopy(semantics),'category':semantics.get('category',rule.get('category','content'))}
    if semantics.get('example_boundary'):
        result['original_statement']=rule['statement']
        result['statement']='\n'.join(o['statement'] for o in semantics.get('obligations',[]))
        result['statement_role']='literal_normative_spans_only'
        result['original_statement_hash']=digest(rule['statement'])
    compiled=semantics.get('compiled_check')
    if compiled and result.get('checker','manual')=='manual':
        result.update(checker=compiled['checker'],value=db.dumps(compiled['value']),rule_key=compiled['rule_key'],execution_method=compiled['method'])
    kinds=semantics.get('chapter_kinds',[])
    previous=canonical(rule.get('scope','global'))
    changed=bool(kinds and (kinds!=[previous] or rule.get('semantic_override')))
    if changed:
        result['scope']=kinds[0] if len(kinds)==1 else 'global'
        def remap(expr):
            expr=deepcopy(expr)
            for key in ('all','any'):
                if key in expr:
                    children=[remap(p) for p in expr[key]]
                    if key=='all':children=[p for p in children if set(p)-{'scope_note','source_conditions','aggregation'}]
                    elif any(not set(p)-{'scope_note','source_conditions','aggregation'} for p in children):return {}
                    if not children:return {k:v for k,v in expr.items() if k not in ('all','any')}
                    expr[key]=children
            if expr.get('field')=='section_kind' and expr.get('op') in ('eq','in'):
                target=expr.get('value');values=target if isinstance(target,list) else [target]
                if previous in {canonical(v) for v in values}:
                    if 'global' in kinds:return {k:v for k,v in expr.items() if k not in ('field','op','value')}
                    replacement=list(dict.fromkeys([v for v in values if canonical(v)!=previous]+kinds))
                    expr.update(op='in',value=replacement)
            return expr
        result['conditions']=remap(decoded(rule.get('conditions'),{}))
    return result


def adopted_overrides(pid,rows,contexts=None):
    overrides={r['key'].rsplit(':',1)[-1]:db.loads(r['value'],{}) for r in db.rows('SELECT key,value FROM settings WHERE key LIKE ?',('rule_semantic_override:'+pid+':%',))}
    result=[];stale=[]
    contexts=contexts if contexts is not None else source_contexts(pid,[r for r in rows if r['id'] in overrides])
    for row in rows:
        decision=overrides.get(row['id'])
        if decision and decision.get('basis_revision')==semantic_basis_revision(row,row.get('conditions',{})) and decision.get('basis_source_context_hash')==contexts.get(row.get('source_id'),{}).get('context_hash'):result.append({**row,'semantic_override':decision})
        else:
            result.append(row)
            if decision:stale.append({'rule_id':row['id'],'reason':'条款或条件已变化，先前适用裁决需要复核'})
    return result,stale


def legacy_profile(rule):
    """Frozen declared fields for pre-semantic packages, with current safety gates.

    This adapter does not invent genre/object corrections or broaden operations.
    Historical results remain readable; source revocation and evidence validation
    still use the current safety contract.
    """
    scope=canonical(rule.get('scope','global'))
    value={'schema':'rules.legacy.safe.v1','kind':'constraint','document_kind':'graduation_thesis','stages':['compose','review','plan','research','format','export','project_setup'],
        'target':'section','chapter_kinds':[] if scope=='global' else [scope],
        'operations':decoded(rule.get('operations'),[]),'category':rule.get('category','content'),
        'aggregation':decoded(rule.get('conditions'),{}).get('aggregation','each_section'),
        'obligations':[],'requires_source_review':False,'legacy_compatibility':True,'original_scope':scope}
    value['hash']=digest(value)
    return value
