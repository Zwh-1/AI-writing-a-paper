"""Reconcile a changed outline against the source budget without modifying prose."""
from fastapi import HTTPException
from . import db, paper_budget as budgets
from .writing_agent.common import digest


def changes(pid, rid, rows):
    event=db.one("SELECT payload FROM paper_budget_events WHERE project_id=? AND budget_revision_id=? AND kind='draft_created'",(pid,rid))
    prior=db.loads((event or {}).get('payload'),{}).get('source_budget_revision_id')
    if not prior:return None
    sources=db.rows('''SELECT s.title,b.section_id,b.target_words AS target,b.locked FROM paper_budget_sections b
                       JOIN sections s ON s.id=b.section_id JOIN paper_budgets p ON p.id=b.budget_revision_id
                       WHERE b.budget_revision_id=? AND p.project_id=? AND s.project_id=? ORDER BY s.position,s.id''',(prior,pid,pid))
    old={s['section_id'] for s in sources};new={r['section_id'] for r in rows}
    if old==new:return None
    return dict(source_revision_id=prior,sources=sources,removed=[r for r in sources if r['section_id'] not in new],
                added=[dict(section_id=r['section_id'],title=r['title'],target=r['target']) for r in rows if r['section_id'] not in old])


@db.atomic
def restructure(pid,rid,body):
    b=budgets._get_budget(pid,rid)
    if not b or b['status']!='draft':raise HTTPException(409,'请先按新目录建立草案')
    data=budgets._serialize(pid,b);delta=data.get('outline_changes')
    if not delta or body.get('expected_hash')!=data['revision_hash']:raise HTTPException(409,'目录或预算已变化，请重新核对')
    old={r['section_id']:r for r in delta['sources']};new={r['section_id']:r for r in data['sections']}
    src=body.get('sources');ids=body.get('sections')
    for keys,allowed in [(src,old),(ids,new)]:
        if not isinstance(keys,list) or not keys or not all(isinstance(k,str) and k in allowed for k in keys) or len(set(keys))!=len(keys):
            raise HTTPException(422,'请选择有效且不重复的章节')
        if any(allowed[k]['locked'] for k in keys):raise HTTPException(409,'不能重新分配锁定章节')
    if (set(src)&new.keys())-set(ids) or any(not new[k]['included'] for k in ids):raise HTTPException(409,'原章节仍计入或新章节未计入，请核对范围')
    total=sum(old[k]['target'] for k in src);mode=body.get('mode')
    if mode=='merge' and len(src)>1 and len(ids)==1:
        if body.get('reviewed_duplicates') is not True:raise HTTPException(409,'请先核对重复论点，再输入去重后的目标')
        total=budgets._int(body.get('deduplicated_target'),'去重后的目标')
    elif not (mode=='split' and len(src)==1 and len(ids)>1):raise HTTPException(422,'拆分需要一对多，合并需要多对一')
    assigned=budgets._allocate(total,[new[k] for k in ids])
    reserve=b['total_target']-sum(assigned.get(k,r['target']) for k,r in new.items() if r['included'])
    if reserve<0:raise HTTPException(409,'余量不足，请先调整其他章节区间或目标')
    result=dict(mode=mode,sources=src,assigned=assigned,reserve=reserve,revision_hash=data['revision_hash'])
    if body.get('apply') is not True:return {**result,'preview_hash':digest(result)}
    if body.get('preview_hash')!=digest(result):raise HTTPException(409,'请先预览当前分配结果')
    budgets.update_draft(pid,rid,dict(sections=[dict(section_id=k,target=v) for k,v in assigned.items()],reserve=reserve))
    db.execute('INSERT INTO paper_budget_events VALUES(?,?,?,?,?,?)',(db.uid(),pid,rid,'restructure',db.dumps(result),db.now()))
    return budgets._serialize(pid,budgets._get_budget(pid,rid))
