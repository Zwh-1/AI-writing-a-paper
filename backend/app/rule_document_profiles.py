"""Document/section profiles and literal context dependencies. No authority guesses."""
import re,hashlib,json
from copy import deepcopy
VERSION='rule.document.profile.v1'
KINDS={'graduation_thesis','literature_assignment','proposal','retrieval_assignment','tool_tutorial','assessment_rubric','thesis_example'}
def digest(value):return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
def profile(source,override=None):
    source=source or {};name=source.get('source_file',source.get('name',''));text=source.get('page_text') or source.get('text','')
    result={'schema':VERSION,'file_id':source.get('file_id',source.get('id')),'file_sha256':source.get('file_sha256',source.get('sha256')),
        'document_kind':'graduation_thesis','identity_status':'course_unverified','authority':'course','reference_chain':[],
        'origin':'host_document_profile','section_role':None,'no_project_fact_adoption':True}
    if source.get('role')=='example':result.update(document_kind='thesis_example',identity_status='example_only',authority='reference')
    elif source.get('source_kind')=='grading_criteria' or re.search('等级划分|评分说明|评级说明',name):result.update(document_kind='assessment_rubric',authority='rubric')
    elif re.search(r'实训\s*3[：:]?.*文献整理|独立.*文献综述',name):result['document_kind']='literature_assignment'
    elif re.search(r'关键词分析与检索策略|实训二',name):result['document_kind']='retrieval_assignment'
    elif re.search(r'endnote',name,re.I):result['document_kind']='tool_tutorial'
    elif re.search(r'开题报告',name):result['document_kind']='proposal'
    if re.search(r'指导手册|毕业论文.*内容要求',text):
        result['reference_chain']=[{'kind':'course_page','file_id':result['file_id'],'page':source.get('page_number')},{'kind':'cited_handbook','identity_status':'pending','year':next(iter(re.findall(r'20\d{2}届',text)),None)}]
    if override:
        result.update({k:deepcopy(v) for k,v in override.items() if k in {'document_kind','identity_status','reason','reviewed_at','section_role'}})
    result['hash']=digest(result);return result

def list_dependencies(text,context):
    groups=[]
    requirements=[(r'四个层次',['背景','问题','技术','目的']),
        (r'五要素',['背景','问题','方法','成果','价值']),
        (r'四个核心组成',['状态变量','业务函数','Event','权限控制']),
        (r'三个动词',['整理','分析','评价'])]
    for pattern,members in requirements:
        if not re.search(pattern,text):continue
        found=[]
        for member in members:
            match=re.search(r'(?m)^\s*(?:[①②③④⑤⑥\d.、\s]*)'+re.escape(member)+r'(?:[（(:：\s]|$)',context)
            if match:found.append({'member':member,'char_start':match.start(),'char_end':match.end(),'quote':match.group()})
        groups.append({'kind':'literal_list','expected_members':members,'members':found,'resolved':len(found)==len(members)})
    if re.search(r'这几个|这两个|以下常见|参照这张|此类案例|这条链条|这条主线',text):
        groups.append({'kind':'deictic_reference','resolved':False,'reason':'需要明确列举对象或跨页依赖，文本长度不能证明已解决'})
    return groups

def enrich(value,rule,source):
    source=source or {};text=rule.get('statement','');context=source.get('page_text') or source.get('text','')
    p=source.get('document_profile') or profile(source);value['document_profile']=p
    if rule.get('source_id'):
        explicit_kind=value.get('document_kind','graduation_thesis')
        value['document_kind']=p['document_kind'] if p['document_kind'] in {'assessment_rubric','thesis_example'} or explicit_kind=='graduation_thesis' else explicit_kind
        if p['document_kind'] in {'assessment_rubric','thesis_example'}:value.update(kind='reference',stages=['research','review'],target='research_process')
        if value['document_kind'] in {'tool_tutorial','retrieval_assignment'}:value.update(kind='workflow',stages=['research'],target='research_process')
        if re.search(r'明确检索关键词|选择权威数据库|建立文献阅读清单|收集与研究主题相关.*研究成果',text):
            value.update(kind='workflow',stages=['research'],target='search_keywords' if '关键词' in text else 'research_process')
        if re.search(r'统一.*阿拉伯数字.*标题名',text):value.update(kind='constraint',stages=['format','export','review'],target='heading_numbering',category='format')
    if '关键词' in text and value['kind']!='workflow':
        if re.search(r'标签|【关键词】.*黑体',text):value['target']='keyword_label'
        elif re.search(r'关键[词字].*(?:楷体|分号|分隔)',text):value['target']='keyword_terms'
    if re.search(r'三线表|顶线.*底线.*栏目线',text):value.update(target='table_layout',category='format',stages=['format','export','review'])
    if re.search(r'表序和表题|表题.*位于.*上方',text):value.update(target='table_caption',category='format',stages=['format','export','review'])
    if re.search(r'续表|表头应重复',text):value.update(target='continued_table',category='format',stages=['format','export','review'])
    if re.search(r'图序|先文后图',text):value.update(target='figure_layout',category='format',stages=['format','export','review'])
    deps=list_dependencies(text,context)
    if deps:
        value['context_dependencies']=deps;value['requires_source_review']=not all(d['resolved'] for d in deps)
        value['context']={'text':context,'source_id':rule.get('source_id'),'context_hash':source.get('context_hash'),'role':'interpretation_only_not_current_project_evidence'}
        if value['requires_source_review'] and rule.get('source_id'):value.update(kind='unresolved_context',stages=['research','plan'])
        elif value.get('kind')=='unresolved_context':value.update(kind='constraint',stages=['compose','review','plan'])
    anomalies=[]
    if re.search(r'比例仅供参考',context):
        amounts=[float(x) for x in re.findall(r'(?m)^\s*(\d+(?:\.\d+)?)\s*%',context)]
        if len(amounts)>=2 and abs(sum(amounts)-100)>1:anomalies.append({'kind':'percentage_sum','observed':sum(amounts),'expected':100,'raw_values':amounts})
    if 'GB/T 3179' in text:anomalies.append({'kind':'source_identifier_pending','literal':'GB/T 3179','do_not_autocorrect':True})
    value['source_anomalies']=anomalies
    if anomalies:value.update(requires_source_review=True,kind='unresolved_context',stages=['research','plan'])
    value['quantity_qualifiers']=re.findall(r'原则上|一般|不宜|约|左右|可微调|仅供参考',text)
    if value['quantity_qualifiers']:value.pop('compiled_check',None)
    return value
