"""Bind plan structures to the author-approved projection without changing legacy plans."""
from . import db
from .writing_agent.common import digest,fail


def projection(pid,required=False):
    row=db.one('SELECT h.project_id,h.confirmed_revision_id,r.* FROM outline_heads h LEFT JOIN outline_revisions r ON r.id=h.projected_revision_id WHERE h.project_id=?',(pid,))
    if not row:return None
    if row['id'] and row['id']==row['confirmed_revision_id'] and row['state']=='projected':return row
    if required:fail('PLAN_OUTLINE_MISMATCH','请完成作者提纲检查、确认和结构投影',409)


def basis(pid):
    r=projection(pid)
    if not r:return {}
    return {'outline_revision_id':r['id'],'requirement_snapshot_id':r['requirement_snapshot_id'],
        'outline_meanings':{n['id']:digest({k:n.get(k) for k in ('purpose','scope_out','required_claims','research_question_ids','evidence_requirements','planned_outputs','dependencies','heading_node_id')}) for n in db.loads(r['content_json'],{})['nodes']}}


def nodes(r):
    return [dict(id=n['id'],outline_node_id=n['id'],section_id=n['section_id'],parent_id=n['parent_id'],heading_node_id=n.get('heading_node_id'),title=n['title'],kind=n.get('kind','body'),purpose=n['purpose'],scope_out=n['scope_out'],task_ids=[],new_section=False,receives=[],delivers=n['planned_outputs']) for n in db.loads(r['content_json'],{})['nodes']]


def bind(pid,plan):
    r=projection(pid,True)
    if not r:return
    author=nodes(r);lookup={(n['section_id'],n['heading_node_id']):n for n in author};by={n['id']:n for n in plan['nodes']}
    for n in plan['nodes']:
        source=lookup.get((n['section_id'],n['heading_node_id']))
        if not source or n['new_section'] or n.get('outline_node_id') not in (None,source['id']) or n['title']!=source['title']:
            fail('PLAN_OUTLINE_MISMATCH','章节或标题与作者投影不一致',409,node_id=n['id'])
        n.update(outline_node_id=source['id'],kind=source['kind'],purpose=source['purpose'],scope_out=source['scope_out'])
    owners={n['outline_node_id']:n for n in plan['nodes']}
    if len(owners)!=len(author) or len(owners)!=len(by):fail('PLAN_OUTLINE_MISMATCH','每个投影小节需要唯一的计划节点',409)
    for n in author:
        item=owners[n['id']]
        if (by.get(item['parent_id']) or {}).get('outline_node_id')!=n['parent_id']:fail('PLAN_OUTLINE_MISMATCH','计划父级偏离提纲',409,node_id=item['id'])
    plan['nodes']=[owners[n['id']] for n in author]
    for task in plan['tasks']:
        if task['assertion']=='result' and not any(req['id'] in task['evidence_requirement_ids'] and req['required'] and set(req['source_types'])<={'execution','data','deployment'} for req in plan['requirements']):fail('PLAN_RESULT_OBLIGATION','结果任务需要专用的实测证据要求',task_id=task['id'])


def meaning(plan,n):
    key=n.get('outline_node_id')
    return {'outline_node_id':key,'outline_meaning':plan['basis'].get('outline_meanings',{}).get(key)} if key else {}
