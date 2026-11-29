"""Bounded navigation tools. These never create primary evidence from summaries."""
from fastapi import HTTPException
from . import knowledge_graph as graph, knowledge_wiki as wiki, knowledge_lineage as lineage

NAMES={'search_graph','read_graph_assertion','search_wiki','read_wiki_page','get_knowledge_lineage'}

def execute(pid,name,args,task=None):
    if task is None:
        from .task_transitions import active_owner
        from . import db
        owner=active_owner()
        task=db.one('SELECT * FROM tasks WHERE id=?',(owner['id'],)) if owner else None
    from . import writing_isolation
    if task and writing_isolation.enabled(task=task):
        if name=='search_wiki':return {'pages':[],'scope':'independent_regeneration_originals_only'}
        if name=='search_graph':return {'nodes':[],'claims':[],'scope':'independent_regeneration_originals_only'}
        lineage.fail('INDEPENDENT_HISTORY_DENIED','独立重写不读取历史综合、图谱与经验导航',409)
    if name=='search_graph':
        result=graph.search(pid,args['query'],args.get('namespace','literature'),args.get('depth',1),30,20,True)
        return {'nodes':[{'id':n['id'],'name':n['name'],'kind':n['kind']} for n in result['nodes']],
                'claims':[{'claim_id':a['claim_version_id'],'preview':a['proposition']['statement'][:180],'source_count':len(a['sources']),'support_state':a['support_state']} for a in result['assertions']],
                'scope':'navigation_preview_not_evidence','next_action':'read_graph_assertion，然后按原文位置实际阅读'}
    if name=='read_graph_assertion':return graph.get_assertion(pid,args['claim_id'],True)
    if name=='search_wiki':
        result=wiki.search(pid,args['query'],args.get('namespace','literature'),min(8,max(1,args.get('limit',4))),True)
        if task:
            from .memory_topics import guard_page
            allowed=[]
            for page in result['items']:
                try:
                    if page['slug'].startswith('memory-'):guard_page(pid,page['id'],page['version']['id'],task)
                except HTTPException:continue
                allowed.append(page)
            result['items']=allowed
        return {'pages':[{'id':p['id'],'title':p['title'],'version_id':p['version']['id'],'blocks':len(p['blocks'])} for p in result['items']],'scope':'derived_page_catalogue_not_evidence'}
    if name=='read_wiki_page':
        page=wiki.get_page(pid,args['page_id'],remote=True,task=task);offset=args.get('offset',0);limit=args.get('limit',3)
        if not 0<=offset<=10000 or not 1<=limit<=6:lineage.fail('INVALID_TOOL_ARGUMENTS','Wiki分页范围无效',422)
        return {'page_id':page['id'],'title':page['title'],'version_id':page['version']['id'],'blocks':page['blocks'][offset:offset+limit],
                'total_blocks':len(page['blocks']),'next_offset':offset+len(page['blocks'][offset:offset+limit]),'scope':'derived_synthesis_requires_original_reading'}
    return lineage.trace(pid,args['kind'],args['identity'],True,80)
