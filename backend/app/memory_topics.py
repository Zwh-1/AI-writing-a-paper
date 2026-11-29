"""Frozen, bounded topic directories whose leaves remain independently checked."""
from fastapi import HTTPException
from . import db,resource_refs,research_records as records,memory_learning as learning


def snapshot(pid):
    result=[]
    for row in db.rows("SELECT id,title,current_version_id FROM wiki_pages WHERE project_id=? AND slug LIKE 'memory-%' AND current_version_id IS NOT NULL ORDER BY id",(pid,)):
        try:ref=resource_refs.make(pid,'wiki_version',row['current_version_id'])
        except HTTPException:continue
        result.append({'id':row['id'],'title':row['title'],'version_id':row['current_version_id'],'source_ref':ref})
    return result


def select(pid,snap,query,task=None,*,max_bytes=2000):
    if not snap.get('learning_policy',{}).get('enabled',True):return []
    from .knowledge_wiki import get_page
    from .parsers import tokens
    words=set(tokens(query).split());items=[];used=0
    for ref in snap.get('learning_topics',[]):
        try:
            resource_refs.validate(pid,[ref['source_ref']],remote=True)
            page=get_page(pid,ref['id'],ref['version_id'],remote=True,task=task)
            leaves=[r for block in page['blocks'] for r in block['sources'] if r['type']=='note']
            if not leaves:continue
            for leaf in leaves:
                row=records.get(pid,leaf['id'],'note')
                if learning.applicability(pid,row,task)!='applicable':raise HTTPException(409,'主题包含待复查记忆')
            text=ref['title']+' '+' '.join(block['text'] for block in page['blocks'])
            if words and not words&set(tokens(text).split()):continue
            item={'page_id':ref['id'],'version_id':ref['version_id'],'title':ref['title'],
                'source_ref':ref['source_ref'],'read_with':{'tool':'read_wiki_page','page_id':ref['id']},
                'evidence':False,'scope':'topic_directory_not_read'}
            size=len(db.dumps(item).encode())
            if used+size>max_bytes:break
            used+=size;items.append(item)
        except HTTPException:continue
        if len(items)>=8:break
    return items


def guard_page(pid,page_id,version_id,task):
    if not task:return
    if task['project_id']!=pid:raise HTTPException(404,'主题不属于任务项目')
    body=db.loads(task.get('payload'),{}) if isinstance(task.get('payload'),str) else task.get('payload',{}) or {}
    if body.get('independent_regeneration') is True:raise HTTPException(409,'独立重写不读取历史综合导航')
    from .ai_runtime.policy import frozen
    snap=frozen(task).get('memory') or {}
    if not snap.get('learning_protocol'):raise HTTPException(409,'旧任务未冻结经验主题目录，请先预览并更新记忆上下文')
    if not snap.get('policy',{}).get('enabled') or not snap.get('learning_policy',{}).get('enabled',True):
        raise HTTPException(409,'本任务未启用经验主题读取')
    ref=next((item for item in snap.get('learning_topics',[]) if item['id']==page_id),None)
    if not ref or ref['version_id']!=version_id:raise HTTPException(409,'主题不属于本任务冻结的导航版本')
