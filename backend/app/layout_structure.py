"""Bind provider layout blocks to their heading hierarchy and source context."""
from .document_context import enrich
VERSION='layout-structure-v2'


def engine(record):
    data=record['data']
    return 'studio:'+data['provider']+':'+data['blob_sha256'][:16]+':'+VERSION


def legacy_engine(record):
    return engine(record).rsplit(':',1)[0]


def annotate(blocks,provider):
    pages={};headings={};entries={}
    for index,block in enumerate(blocks,1):
        if block.get('excluded_from_body'):continue
        page=pages.setdefault(block['page'],{'number':block['page'],'text':'','blocks':[],'origin':provider,'context_stream':'provider-layout:'+provider})
        if page['text']:page['text']+='\n\n'
        start=len(page['text']);page['text']+=block['text'];level=block.get('heading_level') or 1
        if block['type']=='heading':headings={k:v for k,v in headings.items() if k<level};headings[level]=block['text'][:240]
        mapping=block.get('canonical_geometry') or {}
        value={'start':start,'end':len(page['text']),'kind':block['type'],'heading_path':[headings[k] for k in sorted(headings)],
               'level':level if block['type']=='heading' else None,'bbox':mapping.get('bbox'),
               'table_structure':block.get('table_structure'),'block_role':block.get('block_role') or block['type']}
        page['blocks'].append(value);entries[index]=value
    enrich(list(pages.values()))
    return entries
