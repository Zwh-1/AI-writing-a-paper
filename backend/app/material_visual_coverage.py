"""Report original visual pages with no supplied readable observation."""
from . import db


@db.read_session()
def unread_pages(fid):
    connection=db.active_transaction() or db._read_connection()
    stamp=db.read_change_stamp()
    cached=getattr(connection,'_visual_reading_cache',None)
    if not cached or cached['stamp']!=stamp:
        cached={'stamp':stamp,'files':{}};connection._visual_reading_cache=cached
    if fid in cached['files']:return cached['files'][fid]
    states=db.setting('material_parse:'+fid,{}).get('page_states',{})
    rows=db.rows("SELECT *,json_extract(locator,'$.transcription_scope') AS scope,json_extract(locator,'$.parse_id') AS parse_id FROM sources WHERE file_id=? AND length(trim(text))>0 AND method IN ('windows_ocr','unverified_image_transcript','visual_transcription','assistant_visual_excerpt','advanced_layout')",(fid,))
    observed={r['page_id'] for r in rows if r['method'] in ('windows_ocr','unverified_image_transcript') or r['scope']=='complete_image_text'}
    from collections import defaultdict
    from .document_observations import observations
    by_page=defaultdict(list)
    for row in rows:by_page[row['page_id']].append(row)
    incomplete={}
    superseded=db.setting('document_observation_supersessions',{})
    for page_id,sources in by_page.items():
        issues={issue for observation in observations(sources,superseded,preserve_unverified=True) for issue in observation['issues']}
        issues-={'ocr_requires_original_comparison','retained_beyond_verified_excerpt'}
        if issues:incomplete[page_id]=sorted(issues)
    observed-=set(incomplete)
    head=db.one('SELECT p.* FROM knowledge_heads h JOIN knowledge_parses p ON p.id=h.parse_id WHERE h.file_id=?',(fid,))
    if head and head['strategy']=='layout':
        from .knowledge_units import parse_current
        if parse_current(head):observed.update(r['page_id'] for r in rows if r['method']=='advanced_layout' and r['parse_id']==head['id'])
    result=[]
    for page in db.rows("SELECT id,page_number FROM pages WHERE file_id=? AND has_visual=1 AND review_state NOT IN ('reviewed','not_applicable') ORDER BY page_number",(fid,)):
        state=states.get(page['id'],{}).get('ocr_state')
        issues=incomplete.get(page['id'],[])
        if page['id'] in observed or state in ('reviewed','excluded') or (not issues and state in ('not_needed','no_text')):continue
        result.append({'page_id':page['id'],'page':page['page_number'],'pages':[page['page_number']],
            'kind':'original_image_not_read','text':'本页原图尚无可供本次读取的完整文字观察',
            'observation_issues':issues,
            'reason':'图片文字片段存在缺失或冲突，需补充读取并核对原图' if issues else '请补充提取或核对原图后再判断；标题和已有文字不能代替尚未读取的图片内容'})
    cached['files'][fid]=result
    return result
