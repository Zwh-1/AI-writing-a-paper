"""Split readable visual units without imposing a total figure or table quota."""
from copy import deepcopy
import json
import math

LANES=('database_tables','frontend_pages','api_routes','test_cases','execution_records','domain_facts')


def chunks(values,size):
    return [values[start:start+size] for start in range(0,len(values),size)]


def table_parts(spec):
    if spec.get('kind')!='three_line_table':return [spec]
    groups=[];current=[]
    for row in spec['rows']:
        candidate={**spec,'rows':[*current,row]}
        if current and (len(current)>=100 or len(json.dumps(candidate,ensure_ascii=False).encode())>180000):
            groups.append(current);current=[]
        current.append(row)
    if current:groups.append(current)
    if not groups:return [spec]
    return [{**spec,'rows':rows,'title':spec['title'] if len(groups)==1 else spec['title'][:75]+f'（{i+1}/{len(groups)}）'}
            for i,rows in enumerate(groups)]


def relation_batches(relations):
    groups=[];current=[];names=set()
    for relation in relations:
        added={relation[0]['name'],relation[1]['name']}
        if current and (len(names|added)>6 or len(current)>=12):
            groups.append(current);current=[];names=set()
        current.append(relation);names.update(added)
    if current:groups.append(current)
    return groups


def _view(materials,**lanes):
    result={**materials,**{lane:[] for lane in LANES}}
    result.update(lanes)
    return result


def _fact_parts(facts,category):
    result=[]
    for fact in facts:
        detail=fact.get('detail') or {}
        fields={'class':{'attributes':12,'operations':12},'circuit':{'inputs':8,'outputs':4,'components':6}}.get(category,{})
        parts=max([1]+[math.ceil(len(detail.get(key) or [])/size) for key,size in fields.items()])
        for i in range(parts):
            cloned=deepcopy(fact)
            for key,size in fields.items():
                groups=chunks(detail.get(key) or [],size)
                cloned.setdefault('detail',{})[key]=groups[min(i,len(groups)-1)] if groups else []
            result.append(cloned)
    return result


def material_views(kind,materials):
    if kind in ('flowchart','class_diagram','circuit'):
        category={'flowchart':'branch','class_diagram':'class','circuit':'circuit'}[kind]
        limit={'flowchart':8,'class_diagram':6,'circuit':1}[kind]
        groups={}
        for fact in materials.get('domain_facts',[]):
            if fact.get('category')==category:groups.setdefault(fact.get('path') or '',[]).append(fact)
        views=[]
        for facts in groups.values():
            expanded=_fact_parts(facts,category)
            # Parts of one class must not masquerade as several classes in one frame.
            batches=[[part] for part in expanded] if category=='class' and len(expanded)>len(facts) else chunks(expanded,limit)
            views.extend(_view(materials,domain_facts=part) for part in batches)
        return views
    if kind=='module':
        entries=[]
        for page in materials.get('frontend_pages',[]):
            parts=chunks(page.get('components') or [],8) or [[]]
            entries.extend({**page,'components':part} for part in parts)
        groups=[];current=[];size=1
        for page in entries:
            amount=1+len(page['components'])
            identity=page.get('id') or page.get('route') or tuple(page.get('labels',[]))
            duplicate=any((item.get('id') or item.get('route') or tuple(item.get('labels',[])))==identity for item in current)
            if current and (size+amount>20 or duplicate):groups.append(current);current=[];size=1
            current.append(page);size+=amount
        if current:groups.append(current)
        return [_view(materials,frontend_pages=group) for group in groups]
    if kind=='structure':
        entries=[]
        for lane in LANES[:-1]:entries.extend((lane,row) for row in materials.get(lane,[]))
        if not entries:entries=[('domain_facts',row) for row in materials.get('domain_facts',[]) if row.get('category')=='contract']
        views=[]
        for part in chunks(entries,6):
            view=_view(materials)
            for lane,row in part:view[lane].append(row)
            views.append(view)
        return views
    return [materials]


def page_quality(spec):
    """Measure native text at the default thesis width and a usable page height."""
    from lxml import etree
    from .visual_delivery import render_vector,vector_metadata,quality,specification
    svg=render_vector(spec);metadata=vector_metadata(svg)
    height=float(etree.fromstring(svg).get('viewBox').split()[3])
    width=min(specification()['width_mm'],210*metadata['logical_width']/height)
    return quality(metadata,width)


def split_view(kind,view):
    if kind=='module':
        rows=view.get('frontend_pages',[])
        if len(rows)>1:
            middle=len(rows)//2
            return [_view(view,frontend_pages=rows[:middle]),_view(view,frontend_pages=rows[middle:])]
        if rows and len(rows[0].get('components') or [])>1:
            values=rows[0]['components'];middle=len(values)//2
            return [_view(view,frontend_pages=[{**rows[0],'components':part}]) for part in (values[:middle],values[middle:])]
        return []
    if kind not in ('class_diagram','circuit','flowchart'):return []
    facts=view.get('domain_facts',[])
    if len(facts)>1:
        middle=len(facts)//2
        return [_view(view,domain_facts=facts[:middle]),_view(view,domain_facts=facts[middle:])]
    if not facts:return []
    fields={'class_diagram':('attributes','operations'),'circuit':('inputs','outputs','components')}.get(kind,())
    detail=facts[0].get('detail') or {}
    if not any(len(detail.get(key) or [])>1 for key in fields):return []
    views=[]
    for index in range(2):
        fact=deepcopy(facts[0])
        for key in fields:
            values=detail.get(key) or []
            middle=(len(values)+1)//2
            fact.setdefault('detail',{})[key]=values[:middle] if index==0 or len(values)<2 else values[middle:]
        views.append(_view(view,domain_facts=[fact]))
    return views
