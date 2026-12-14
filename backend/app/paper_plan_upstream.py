"""Actual upstream products, scoped by checked task spans rather than whole chapters."""
from copy import deepcopy
from . import db, documents, security
from .writing_agent.common import digest, fail


def task_meaning(plan, identity):
    task=next(t for t in plan['content']['tasks'] if t['id']==identity)
    requirements={rid for rid in task['evidence_requirement_ids']}
    visuals=[v for v in plan['content']['visuals'] if v['id'] in task['visual_ids']]
    requirements.update(rid for v in visuals for rid in v['requirement_ids'])
    content=plan['content']
    from .outline_binding import meaning
    node=next(n for n in content['nodes'] if n['id']==task['node_id'])
    bound=meaning(plan,node)
    if bound:bound.update(heading=node['heading_node_id'],versions={e:plan['lineage'].get('evidence_versions',{}).get(e) for r in content['requirements'] if r['id'] in requirements for e in r['evidence_ids']})
    return digest({**bound,'task':task,'requirements':[r for r in content['requirements'] if r['id'] in requirements],
        'visuals':visuals,'edges':[e for e in content['edges'] if e['consumer']==identity],
        'research_question':content['research_question'],'work_scope':content['work_scope'],'method':content['abstract_plan']['approach'],
        'terminology':content['terminology'],'rule_package_id':plan['basis']['rule_package_id']})


def document_for(pid, sid, candidates=None):
    item=(candidates or {}).get(sid)
    if item:
        doc=item.get('document')
        if doc and documents.plain(doc).strip():return doc,item.get('manifest',{})
        if isinstance(item.get('text'),str) and item['text'].strip():
            return documents.normalize(documents.text_document(item['text'])),item.get('manifest',{})
    section=db.one("SELECT * FROM sections WHERE id=? AND project_id=? AND state!='archived'",(sid,pid))
    revision=documents.current(section) if section else None
    if not revision or not revision['text'].strip():return None,{}
    from .writing_agent.provenance import revision_permissions
    revision_permissions(pid,revision['id'])
    return db.loads(revision['document'],{}),{}


def scoped_nodes(pid, plan, sid, task_ids, doc):
    """Only independently checked mappings may narrow an actual read dependency."""
    actual={n.get('attrs',{}).get('nodeId'):n for n in documents.nodes(doc)}
    for row in db.rows("SELECT * FROM paper_plan_execution WHERE project_id=? AND plan_revision=? AND section_id=? AND state IN ('checked','partial_checked') ORDER BY created_at DESC,rowid DESC",(pid,plan['id'],sid)):
        report=db.loads(row['coverage'],{})
        items={i['task_id']:i for i in report.get('items',[]) if i['status']=='covered'}
        if not set(task_ids)<=set(items):continue
        spans=[s for tid in task_ids for s in items[tid].get('spans',[])]
        if not spans or any(s['node_id'] not in actual or digest(documents.plain(actual[s['node_id']]))!=s['text_hash'] for s in spans):continue
        meanings=report.get('task_semantic_hashes',{})
        if meanings and any(meanings.get(tid)!=task_meaning(plan,tid) for tid in task_ids):continue
        wanted={s['node_id'] for s in spans}
        return [n for n in documents.nodes(doc) if n.get('attrs',{}).get('nodeId') in wanted]
    return None


def collect(pid, plan, sid, selected, candidates=None, batch_ids=None):
    from .paper_plan_runtime import dependencies
    tasks={t['id']:t for t in plan['content']['tasks']};nodes={n['id']:n for n in plan['content']['nodes']}
    section_of=lambda tid:nodes[tasks[tid]['node_id']]['section_id']
    needed={};selected=set(selected)
    for edge in plan['content']['edges']:
        if edge['relation']!='follows_output' or edge['consumer'] not in selected:continue
        producer=edge['producer'];source=section_of(producer)
        if source==sid and producer in set(batch_ids or selected):continue
        needed.setdefault(source,set()).add(producer)
    kind=next((n['kind'] for n in nodes.values() if n['section_id']==sid and not n['heading_node_id']),None)
    implicit=dependencies(plan,sid) if kind in ('conclusion','abstract','abstract_en') else set()
    for source in implicit:needed[source]=set()
    inputs=[];outputs=[];gaps=[]
    for source,ids in sorted(needed.items()):
        doc,_=document_for(pid,source,candidates)
        if not doc:
            gaps.append({'section_id':source,'task_ids':sorted(ids),'issues':['所需上游正文尚未产生']});continue
        scoped=scoped_nodes(pid,plan,source,sorted(ids),doc) if ids else None
        # Unchecked historical documents can be read, but never receive narrow reuse.
        blocks=scoped if scoped is not None else [doc]
        text='\n'.join(documents.plain(n) for n in blocks)
        record={'section_id':source,'task_ids':sorted(ids),'node_ids':[n['attrs']['nodeId'] for n in scoped] if scoped else [],
                'text_hash':digest(text),'scope':'checked_tasks' if scoped else 'whole_section',
                'task_semantic_hashes':{tid:task_meaning(plan,tid) for tid in ids}}
        inputs.append(record);outputs.append({'section_id':source,'task_ids':sorted(ids),'text':text,'scope':record['scope']})
    return inputs,outputs,gaps


def validate(pid, plan, inputs, candidates=None):
    for ref in inputs:
        doc,_=document_for(pid,ref['section_id'],candidates)
        if not doc:fail('PLAN_UPSTREAM_CHANGED','所需上游正文已移除',409,section_id=ref['section_id'])
        if any(task_meaning(plan,tid)!=meaning for tid,meaning in ref.get('task_semantic_hashes',{}).items()):
            fail('PLAN_UPSTREAM_CHANGED','上游任务语义已变化',409,section_id=ref['section_id'])
        if ref['scope']=='checked_tasks':
            actual={n.get('attrs',{}).get('nodeId'):n for n in documents.nodes(doc)}
            if any(nid not in actual for nid in ref['node_ids']):fail('PLAN_UPSTREAM_CHANGED','实际消费的上游段落已移除',409)
            text='\n'.join(documents.plain(actual[nid]) for nid in ref['node_ids'])
        else:text=documents.plain(doc)
        if digest(text)!=ref['text_hash']:fail('PLAN_UPSTREAM_CHANGED','实际消费的上游内容已变化，需要核对相关任务',409,section_id=ref['section_id'])
