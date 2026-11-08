"""Frozen source views and durable excerpt identities for research tools."""
from .. import db, resource_refs, research_records, material_policy
from .contracts import digest


def product(pid, ref):
    resource_refs.validate(pid,[ref],remote=True)
    if ref['type']=='file':
        original=research_records.require_file(pid,ref['id'],True)
        from ..knowledge_units import parse_current
        head=db.one('SELECT p.* FROM knowledge_parses p JOIN knowledge_heads h ON h.parse_id=p.id WHERE h.file_id=?',(ref['id'],))
        if head and parse_current(head,original):
            original,parse_id,units=research_records.file_units(pid,ref['id'],True)
        else:
            # Building a new parse would change the selected file's frozen version.
            # Read the existing page text without notes until a new parse is adopted.
            parse_id=None;units=db.rows("SELECT id,text FROM pages WHERE file_id=? AND review_state!='not_applicable' ORDER BY page_number",(ref['id'],))
        return {'source_id':ref['id'],'source_ref':ref,'title':original['name'],
            'classification':'original_text','text':'\n\n'.join(u['text'] for u in units),
            'units':[{'id':u['id'],'source_ref':resource_refs.make(pid,'unit',u['id']),'text_length':len(u['text'])} for u in units] if parse_id else [],
            'parse_id':parse_id,'can_support':material_policy.is_research(original)}
    # Reuse keeps its existing size limits; research reads selected versions in pages.
    from ..product_service import content
    value=content(pid,ref,remote=True,max_text=None)
    if value['images']:
        from .contracts import ResearchStop
        raise ResearchStop('failed','深入研究当前只支持可读取文字的材料')
    return {'source_id':ref['id'],**value,'can_support':can_support(pid,ref)}


def can_support(pid, ref):
    kind=ref['type']
    if kind=='evidence':return True
    fid=ref['id'] if kind=='file' else None
    if kind in ('source','unit'):
        query='SELECT file_id FROM sources WHERE id=?' if kind=='source' else 'SELECT p.file_id FROM knowledge_units u JOIN knowledge_parses p ON p.id=u.parse_id WHERE u.id=?'
        row=db.one(query,(ref['id'],))
        fid=row['file_id'] if row else None
    if not fid:return False
    return material_policy.is_research(research_records.require_file(pid,fid,True))


def excerpt(text,start=0,end=None,**locator):
    from fastapi import HTTPException
    end=min(len(text),start+6000) if end is None else end
    if type(start) is not int or type(end) is not int or not 0<=start<end<=len(text) or end-start>6000:
        raise HTTPException(422,{'code':'INVALID_RANGE','message':'请选择有效且不超过6000字符的原文区间'})
    part=text[start:end];identity=digest([locator,start,end,digest(part)])
    return {'passage_id':identity,'start_cp':start,'end_cp':end,'total_cp':len(text),
        'text_hash':digest(part),'excerpt':part,**locator}


def citations(operations):
    from . import journal
    found={}
    for op in operations:
        value=journal.read(op['result_blob']) or {}
        for part in value.get('reading_receipt',{}).get('provided_passages',[]):
            text=part.get('excerpt')
            if text is None and part.get('text_blob'):
                from .. import security
                text=security.safe_object(part['text_blob']).read_text(encoding='utf-8')
            found[part['passage_id']]={**part,'source_ref':part.get('source_ref') or value.get('reading_receipt',{}).get('source_ref'),'id':part['passage_id'],'excerpt':text or ''}
        # Native writing tools persist document-reading passages inside data.
        # Only text present in the saved response qualifies as a displayed excerpt.
        pid=op.get('project_id') or value.get('provenance',{}).get('project_id')
        def walk(part):
            if isinstance(part,dict):
                if isinstance(part.get('passage_id'),str) and isinstance(part.get('text'),str):
                    ref=part.get('source_ref')
                    if not ref and pid and part.get('unit_id') and part.get('unit_hash'):
                        ref={'project_id':pid,'type':'unit','id':part['unit_id'],'version':part['unit_hash']}
                    found.setdefault(part['passage_id'],{**part,'id':part['passage_id'],'excerpt':part['text'],'source_ref':ref,
                        'start_cp':part.get('char_start',part.get('range_start',0)),'end_cp':part.get('char_end',part.get('range_end',len(part['text'])))})
                for child in part.values():walk(child)
            elif isinstance(part,list):
                for child in part:walk(child)
        walk(value.get('data'))
    return list(found.values())
