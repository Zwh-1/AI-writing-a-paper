"""Shared chapter and rule task vocabulary. No title/date authority guesses."""
ALIASES = {'literature':'literature_review', 'methods':'methodology', 'results':'testing', 'references':'reference'}
LABELS = {
    'global':('全文',), 'body':('正文',), 'abstract':('中文摘要','摘要'),
    'abstract_en':('英文摘要','Abstract'), 'introduction':('绪论','引言','研究背景','研究意义'),
    'literature_review':('文献综述','研究现状','相关研究'),
    'methodology':('研究方法','相关技术','关键技术','技术基础','理论基础'),
    'requirements':('需求分析','系统分析','可行性分析'),
    'system_design':('系统设计','总体设计','架构设计','功能模块设计'),
    'implementation':('系统实现','详细实现','功能实现'),
    'testing':('系统测试','结果分析','测试分析','测试结果'),
    'discussion':('讨论',), 'conclusion':('总结与展望','结论'),
    'reference':('参考文献','书目'), 'appendix':('附录',), 'acknowledgements':('致谢',),
}
OPERATIONS = ('generate','revise','polish','expand','compress','translate')
STAGES = ('compose','review','plan','research','format','export','project_setup')
def canonical(value):
    return ALIASES.get(value,value) if isinstance(value,str) else value

def parts(section):
    kind=canonical(section.get('kind','body'))
    result=[{'kind':kind,'target':'本章适用内容'}]
    title=section.get('title','')
    for candidate,labels in LABELS.items():
        if candidate in {'global','body','abstract','abstract_en','reference','appendix','acknowledgements'}:continue
        label=next((label for label in labels if label in title),None)
        if label and candidate not in {p['kind'] for p in result}:
            result.append({'kind':candidate,'target':'本章“'+label+'”部分'})
    result.extend(section.get('ancestor_parts',[]))
    return result


def scope_matches(scope,section,part_kind):
    scope=canonical(scope)
    if scope=='global' or scope==section.get('id') or scope in section.get('ancestor_ids',[]):return True
    if scope=='body':return part_kind not in {'abstract','abstract_en','reference','appendix','acknowledgements'}
    return scope==canonical(part_kind)


def bind_ancestors(section,sections=None,pid=None):
    """Use declared directory parents, never infer ancestry from body prose."""
    result=dict(section);parents=[];seen={section.get('id')};cursor=section.get('parent_id')
    lookup={s['id']:s for s in sections} if sections is not None else None
    while cursor:
        if cursor in seen or len(parents)>=16:
            from fastapi import HTTPException
            raise HTTPException(422,'目录层级存在循环或超过16层')
        seen.add(cursor)
        if lookup is not None:parent=lookup.get(cursor)
        else:
            from . import db
            parent=db.one('SELECT id,kind,title,parent_id FROM sections WHERE id=? AND project_id=?',(cursor,pid))
        if not parent:
            if lookup is None:
                from fastapi import HTTPException
                raise HTTPException(409,'父章节不存在或不属于当前项目，不能省略其规则')
            break
        kind=canonical(parent['kind'])
        if kind not in {'abstract','abstract_en','reference','appendix','acknowledgements'}:
            parents.append({'kind':kind,'target':'父章“'+parent.get('title','')+'”中本节实际涉及的内容','inherited':True,'section_id':parent['id']})
        cursor=parent.get('parent_id')
    result['ancestor_parts']=parents;result['ancestor_ids']=[p['section_id'] for p in parents]
    return result
