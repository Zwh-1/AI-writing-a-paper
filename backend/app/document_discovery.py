"""Document navigation over allowed files; summaries never become evidence."""
from fastapi import HTTPException
from . import db
from .search_ranking import details


@db.read_session()
def discover(pid,query,files,books):
    allowed={file['id'] for file in files};hits={};scores={}
    if not allowed:return hits,scores
    def record(fid,channel,score,**extra):
        item=hits.setdefault(fid,{'match_channels':[],'navigation_only':True,'semantic_support':'not_checked'})
        if channel not in item['match_channels']:item['match_channels'].append(channel)
        item.update(extra);scores[fid]=max(scores.get(fid,0),score)
    for file in files:
        metadata=file['name']+' '+db.dumps([r['metadata'] for r in books.get(file['id'],[])])
        match=details(metadata,query)
        if match['term_coverage'] or query.casefold() in metadata.casefold():record(file['id'],'document_metadata',4*match['term_coverage']+1)
    from .parsers import keyword_search
    ids=sorted(allowed)
    for start in range(0,len(ids),1000):
        for hit in keyword_search(pid,query,'all',100,file_ids=ids[start:start+1000]):
            match=hit['match_details'];channels=match['channels']
            record(hit['file_id'],'original_text' if 'original_text' in channels else 'document_title',
                3*match['term_coverage']+.5*match['title_coverage'],source_id=hit['id'],page_number=hit.get('page_number'))
    # Only summaries that match the query incur the current-source validation.
    from . import material_summary as summary
    for row in db.rows('SELECT s.* FROM material_summaries s JOIN files f ON f.id=s.file_id WHERE f.project_id=? AND f.active=1',(pid,)):
        if row['file_id'] not in allowed:continue
        value=db.loads(row['data'],{});text=db.dumps([value.get('overview',''),value.get('key_points',[]),value.get('topics',[])])
        match=details(text,query)
        if not match['term_coverage']:continue
        try:fingerprint=summary.source(row['file_id'],refresh=False)[2]
        except HTTPException as error:
            if error.status_code in (403,404,409):continue
            raise
        if summary.current_summary(row,fingerprint):record(row['file_id'],'summary_navigation',1.5*match['term_coverage'],summary_scope='derived_navigation_requires_original_reading')
    return hits,scores
