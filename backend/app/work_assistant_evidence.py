"""Bounded navigation of actual section/citation/claim/evidence paths."""
from fastapi import HTTPException
from . import db, security
from . import work_assistant_store as store


def source_node(pid,kind,identity):
    node={'id':kind+':'+identity,'type':kind,'identity':identity,'title':identity,'state':'current','location':None}
    if kind=='source':
        row=db.one('SELECT s.*,f.name,f.active,f.project_id,p.page_number,p.review_state FROM sources s JOIN files f ON f.id=s.file_id LEFT JOIN pages p ON p.id=s.page_id WHERE s.id=? AND f.project_id=?',(identity,pid))
        if not row:return None
        node.update(title=row['name'],text=row['text'][:1600],locator=db.loads(row['locator'],{}),file_id=row['file_id'],
                    state='current' if row['active'] and row['review_state']!='not_applicable' else 'stale',
                    location={'page':'materials','fileId':row['file_id'],'pageNumber':row['page_number'] or 1})
    elif kind=='evidence':
        from .writing_agent import evidence
        try:item=evidence.get(pid,identity)
        except HTTPException:return None
        payload=item['payload'];loc=payload.get('locator',{})
        file_id=payload.get('file_id')
        if item['origin_type']=='source':
            source=db.one('SELECT file_id FROM sources WHERE id=?',(item['origin_id'],));file_id=source['file_id'] if source else file_id
        current=item['version_current'] and item['validity']=='current'
        if item['origin_type']=='source':
            from .resource_refs import version_of
            try:version_of(pid,'source',item['origin_id'])
            except HTTPException:current=False
        node.update(title=payload.get('title') or payload.get('path') or item['kind'],text=payload.get('text','')[:1600],
                    state='current' if current else 'stale',
                    evidence_kind=item['kind'],locator=db.loads(item['locator_json'],{}),file_id=file_id)
        if file_id:node['location']={'page':'materials','fileId':file_id,'pageNumber':loc.get('page',1)}
        elif item['origin_type']=='code':node['location']={'page':'agent-writing'}
    elif kind=='file':
        row=db.one('SELECT * FROM files WHERE id=? AND project_id=?',(identity,pid))
        if not row:return None
        node.update(title=row['name'],file_id=identity,state='current' if row['active'] else 'stale',location={'page':'materials','fileId':identity})
    elif kind=='reference':
        row=db.one('SELECT * FROM bibliography WHERE id=? AND project_id=?',(identity,pid))
        if not row:return None
        node.update(title=db.loads(row['metadata'],{}).get('title','文献'),file_id=row['file_id'],location={'page':'references'})
    elif kind=='fact':
        row=db.one('SELECT * FROM facts WHERE id=? AND project_id=?',(identity,pid))
        if not row:return None
        node.update(title=row['label'],text=row['statement'][:1600],location={'page':'research'})
    elif kind=='asset':
        row=db.one('SELECT * FROM artifacts WHERE id=? AND project_id=?',(identity,pid))
        if not row:return None
        node.update(title=row['name'],location={'page':'products','assetId':identity})
    else:
        from . import resource_refs
        try:resource_refs.version_of(pid,kind,identity)
        except HTTPException:return None
        node['location']={'page':'references'}
    return node


def graph(pid, section_id=None, file_id=None, query=''):
    security.require_project(pid)
    if section_id:store.section(pid,section_id)
    if file_id:store.original(pid,file_id)
    sections=db.rows("SELECT id,title,current_revision_id,stale FROM sections WHERE project_id=? AND state!='archived' ORDER BY position",(pid,))
    if section_id:sections=[s for s in sections if s['id']==section_id]
    nodes={};edges=[];omitted=0;sections_with_sources=set()
    def add(node):
        nonlocal omitted
        if not node:return None
        if node['id'] in nodes:return node['id']
        if len(nodes)>=1500:omitted+=1;return None
        nodes[node['id']]=node;return node['id']
    def link(a,b,relation):
        nonlocal omitted
        if a and b and len(edges)<2500:edges.append({'from':a,'to':b,'relation':relation})
        elif a and b:omitted+=1
    for section in sections:
        sid=add({'id':'section:'+section['id'],'type':'section','identity':section['id'],'title':section['title'],
                 'state':'stale' if section['stale'] else 'current','location':{'page':'editor','sectionId':section['id']}})
        revision=section['current_revision_id']
        if not revision:continue
        citations=db.rows('SELECT * FROM citations WHERE revision_id=? LIMIT 300',(revision,))
        for cite in citations:
            cid=add({'id':'citation:'+cite['id'],'type':'citation','identity':cite['id'],'title':cite['excerpt'][:100] or '引用依据',
                     'state':cite['support'],'location':{'page':'editor','sectionId':section['id']}})
            link(sid,cid,'包含引用')
            for source_id in db.loads(cite['source_ids'],[]):
                source=add(source_node(pid,'source',source_id));link(cid,source,'引用原文')
                if source:sections_with_sources.add(section['id'])
            ref=add(source_node(pid,'reference',cite['reference_id']));link(cid,ref,'文献记录')
        claims=db.rows('SELECT DISTINCT c.* FROM claim_versions c JOIN sentence_claim_links l ON l.claim_version_id=c.id JOIN sentence_spans s ON s.id=l.sentence_id JOIN document_analyses a ON a.id=s.analysis_id WHERE a.revision_id=? AND c.project_id=? LIMIT 200',(revision,pid))
        for claim in claims:
            prop=db.loads(claim['proposition_json'],{})
            cid=add({'id':'claim:'+claim['id'],'type':'claim','identity':claim['id'],'title':str(prop.get('statement') or prop.get('text') or prop.get('subject') or claim['claim_key'])[:300],
                     'text':db.dumps(prop)[:1600],'state':claim['source_state'],'location':{'page':'editor','sectionId':section['id']}})
            link(sid,cid,'包含论点')
            for rel in db.rows('SELECT evidence_id,relation FROM claim_evidence_links WHERE claim_version_id=? LIMIT 100',(claim['id'],)):
                eid=add(source_node(pid,'evidence',rel['evidence_id']));link(cid,eid,rel['relation'])
                if eid:sections_with_sources.add(section['id'])
        for dep in db.rows('SELECT * FROM dependencies WHERE project_id=? AND section_id=? AND revision_id=? LIMIT 300',(pid,section['id'],revision)):
            typ=dep['upstream_type'].removeprefix('knowledge:')
            source=add(source_node(pid,typ,dep['upstream_id']));link(sid,source,'依赖来源')
            if source:sections_with_sources.add(section['id'])
    selected=set(nodes)
    if file_id or query.strip():
        term=query.strip().casefold()
        selected={key for key,n in nodes.items() if (not file_id or n.get('file_id')==file_id) and (not term or term in (n['title']+' '+n.get('text','')).casefold())}
        # Reverse traversal shows every chapter using a selected original.
        frontier=set(selected)
        while frontier:
            parents={e['from'] for e in edges if e['to'] in frontier}-selected
            selected|=parents;frontier=parents
        if not file_id:
            frontier=set(selected)
            while frontier:
                children={e['to'] for e in edges if e['from'] in frontier}-selected
                selected|=children;frontier=children
    edges=[e for e in edges if e['from'] in selected and e['to'] in selected]
    unique={(e['from'],e['to'],e['relation']):e for e in edges}
    return {'nodes':[n for key,n in nodes.items() if key in selected],'edges':list(unique.values()),
            'unlinked_sections':[s for s in sections if s['id'] not in sections_with_sources],
            'complete':not omitted,'omitted':omitted,'scope':'current_revision_dependencies'}
