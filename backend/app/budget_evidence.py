"""Local, evidence-linked rationale for author review."""
def material(pid,sections,plan_id):
    from .paper_plans import get
    from .paper_plan_runtime import requirement_status
    plan=get(pid,plan_id) if plan_id else {}
    content=plan.get('content',{})
    node_ids={n['id']:n['section_id'] for n in content.get('nodes',[])}
    requirements={r['id']:r for r in content.get('requirements',[])}
    checked={}; result={}
    for s in sections:
        tasks=[t for t in content.get('tasks',[]) if node_ids.get(t['node_id'])==s['id']]
        refs={rid for t in tasks for rid in t.get('evidence_requirement_ids',[])}
        for rid in refs:
            if rid not in checked and rid in requirements:
                checked[rid]=requirement_status(pid,plan,requirements[rid])
        valid=[rid for rid in refs if checked.get(rid,{}).get('ready')]
        ids={eid for rid in valid for eid in checked[rid]['evidence_ids']}
        executed=any(any(item.get('kind')=='test_run' for item in checked[rid]['observations']) for rid in valid)
        testing='测试' in s['title'] or 'test' in s['kind']
        gap=testing and not executed
        state='sufficient' if valid and len(valid)==len(refs) and not gap else 'partial' if valid else 'missing' if refs or gap else 'unknown'
        points=list(dict.fromkeys(p for t in tasks for p in t.get('required_points',[])))
        visuals=len({v for t in tasks for v in t.get('visual_ids',[])})
        implementations=sum('code' in requirements.get(r,{}).get('source_types',[]) for r in refs)
        summary=f'{len(ids)} 条已核对证据，{len(refs)-len(valid)} 项需求未满足'
        if gap:summary+='。缺少真实执行记录或结果材料，只可说明测试设计，不得断言通过'
        elif not refs:summary+='。暂未绑定证据要求，需作者核对'
        weight=min(100,1+len(tasks)+len(points)+visuals+implementations)
        if state in ('missing','partial'):weight=max(1,weight//2)
        why=f"{s['goal'] or s['title']}。{len(tasks)} 项任务、{len(points)} 个论点、{implementations} 项实现依据、{visuals} 项图表。{summary}"
        result[s['id']]=dict(must_cover=points,material_status=state,evidence_summary=summary,
                             evidence_ids=sorted(ids),suggestion=dict(weight=weight,rationale=why,source='local'))
    return result
