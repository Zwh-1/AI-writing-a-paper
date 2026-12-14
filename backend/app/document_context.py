"""Link source blocks for reading; inferred relationships never establish claims."""
import hashlib
import re

ROLES=[('references',r'^(?:参考文献|references|bibliography)\b'),
       ('abstract',r'^(?:摘要|abstract)\b'),('methods',r'^(?:研究方法|实验方法|方法|method(?:s|ology)?|materials and methods)\b'),
       ('results',r'^(?:实验结果|研究结果|结果|results?|evaluation)\b'),('limitations',r'^(?:适用范围|限制|局限|limitations?|constraints?)'),
       ('discussion',r'^(?:讨论|discussion)\b'),('conclusion',r'^(?:结论|conclusions?)\b'),('appendix',r'^(?:附录|appendix)')]


def section_role(path,fallback='body'):
    for heading in reversed(path):
        value=re.sub(r'^\s*(?:第.{1,10}[章节]\s*|\d+(?:\.\d+)*[.、]?\s*)','',heading).strip()
        for role,pattern in ROLES:
            if re.search(pattern,value,re.I):return role
    return fallback


def list_item(text):
    return bool(re.match(r'^\s*(?:[-*+•●▪]\s+|[（(]\d+[)）]\s*|[①②③④⑤⑥⑦⑧⑨⑩])',text))


def enrich(pages):
    streams={}
    for page in pages:
        origin=page.get('origin','');stream=page.get('context_stream') or (origin if origin in ('pdf_geometry_order','ooxml_structure','native_extraction') else origin+':'+str(page.get('source_id') or page['number']))
        for block in page.get('blocks',[]):
            value=page['text'][block['start']:block['end']].strip()
            key=f"{stream}:{page['number']}:{block['start']}:{block['end']}"
            block['block_id']=hashlib.sha256(key.encode()).hexdigest()[:24]
            block.setdefault('context_links',[])
            if block.get('section_role') not in ('toc','front_matter','footnote','endnote','annotation','header','footer','textbox','figure_label'):
                block['section_role']=section_role(block.get('heading_path',[]),block.get('section_role','body'))
            if list_item(value):block['block_role']='list_item'
            block_stream=stream+':'+block['section_role'] if block.get('section_role') in ('header','footer') else stream
            streams.setdefault(block_stream,[]).append((page,block,value))
    def link(source,target,relation,basis='explicit_source_structure'):
        page,block,_=target
        value={'relation':relation,'block_id':block['block_id'],'page':page['number'],
               'char_start':block['start'],'char_end':block['end'],'origin':page.get('origin'),
               'basis':basis,'semantic_support':'not_assessed'}
        if value not in source[1]['context_links']:source[1]['context_links'].append(value)
    for entries in streams.values():
        notes={(block.get('kind'),str(block.get('note_id'))):entry for entry in entries for _,block,_ in [entry] if block.get('note_id')}
        tables_by_page={}
        for index,entry in enumerate(entries):
            page,block,value=entry
            if block.get('containing_figure_bbox'):
                owner=next((e for e in entries if e[0]['number']==page['number'] and e[1]['kind']=='figure' and e[1].get('bbox')==block['containing_figure_bbox']),None)
                if owner:link(entry,owner,'figure_context','native_text_inside_figure_region_requires_review');link(owner,entry,'figure_label','native_text_inside_figure_region_requires_review')
            for ref in block.get('note_references',[]):
                note=notes.get((ref['kind'],str(ref['note_id'])))
                if note:link(entry,note,'note')
            if block['kind'] in ('table','figure'):
                nearby=entries[max(0,index-1):index]+entries[index+1:index+3]
                prefix=r'^(?:表\s*\d|Table\s+\d|续表)' if block['kind']=='table' else r'^(?:图\s*\d|Fig(?:ure)?[. ]+\d)'
                caption=next((e for e in nearby if e[0]['number']==page['number'] and e[1]['kind']=='caption' and re.match(prefix,e[2],re.I)),None)
                if caption is None and block.get('bbox'):
                    box=block['bbox']
                    choices=[e for e in entries if e[0]['number']==page['number'] and e[1]['kind']=='caption' and e[1].get('bbox') and re.match(prefix,e[2],re.I)]
                    def distance(entry):
                        other=entry[1]['bbox'];dx=max(box[0]-other[2],other[0]-box[2],0);dy=max(box[1]-other[3],other[1]-box[3],0)
                        return dx+dy
                    choices=[e for e in choices if distance(e)<100]
                    if choices:caption=min(choices,key=distance)
                if caption:
                    link(entry,caption,'caption','adjacent_caption_requires_original_review');link(caption,entry,'describes','adjacent_caption_requires_original_review')
                    if block['kind']=='table':block.setdefault('table_structure',{})['caption']=caption[2]
                if block['kind']=='table':
                    label=caption[2] if caption else ''
                    number=re.search(r'(?:表|Table)\s*(\d+(?:[.-]\d+)*)',label,re.I)
                    key=number[1] if number else None
                    prior=tables_by_page.get(page['number']-1,[])
                    candidates=[item for item,old_key in prior if not key or old_key==key]
                    if len(candidates)==1 and re.search(r'续表|[（(]续[）)]|\bcont(?:inued|\.)',label,re.I):
                        link(entry,candidates[0],'continued_from','explicit_continuation_caption_requires_review')
                        link(candidates[0],entry,'continued_by','explicit_continuation_caption_requires_review')
                    tables_by_page.setdefault(page['number'],[]).append((entry,key))
                for following in entries[index+1:index+4]:
                    if following[0]['number']!=page['number']:break
                    if following[1]['kind']=='caption':continue
                    if re.match(r'^(?:注[：:]|说明[：:]|来源[：:]|数据来源[：:]|Notes?[：:]|Source[：:])',following[2],re.I):
                        link(entry,following,'note','adjacent_labeled_note_requires_original_review');link(following,entry,'qualifies','adjacent_labeled_note_requires_original_review')
                    else:break
            if index+1<len(entries):
                following=entries[index+1]
                if following[0]['number']==page['number']+1 and block['kind']==following[1]['kind']=='paragraph' and value and following[2] and not re.search(r'[。！？.!?：:；;]$',value) and not list_item(following[2]) and block.get('block_role')!='figure_label' and following[1].get('block_role')!='figure_label':
                    link(entry,following,'possible_continuation','adjacent_pages_unfinished_paragraph_requires_review')
                    link(following,entry,'possible_continuation','adjacent_pages_unfinished_paragraph_requires_review')
    return pages


def requirements(pid,parse_id,passages,remote=False,intent='research'):
    """Return same-version handles for context still requiring an explicit read."""
    from . import db
    wanted={link['block_id'] for passage in passages for link in passage.get('locator',{}).get('context_links',[])}
    if not wanted:return []
    rows=db.rows("SELECT id,kind,locator,review_state,length(text) AS characters FROM knowledge_units WHERE parse_id=? AND json_extract(locator,'$.block_id') IN (SELECT value FROM json_each(?))",(parse_id,db.dumps(sorted(wanted))))
    by_block={db.loads(row['locator'],{}).get('block_id'):row for row in rows};selected={p.get('unit_id') for p in passages};result=[];seen=set()
    for passage in passages:
        for link in passage.get('locator',{}).get('context_links',[]):
            target=by_block.get(link['block_id'])
            if not target or target['id'] in selected:continue
            key=(passage['unit_id'],target['id'],link['relation'])
            if key in seen:continue
            seen.add(key)
            from . import knowledge_units
            from fastapi import HTTPException
            try:
                current=knowledge_units.get(pid,target['id'],remote=remote,intent=intent)
                available=current['current'] and current['review_state']!='excluded'
            except HTTPException as error:
                if error.status_code not in (403,404,409):raise
                available=False
            locator=db.loads(target['locator'],{})
            compact={key:locator[key] for key in ('page','physical_page','bbox','block_id','section_role','heading_path','extraction_origin','paragraph') if key in locator}
            result.append({'from_unit_id':passage['unit_id'],'unit_id':target['id'],'relation':link['relation'],
                'kind':target['kind'],'characters':target['characters'],'locator':compact if available else {key:compact[key] for key in ('page','block_id') if key in compact},
                'available':available,'status':'requires_explicit_read',
                'basis':link['basis'],'semantic_support':'not_assessed'})
    return result


def read_locator(locator,start,end,length):
    """A partial read must not resend the full table through its locator."""
    if start==0 and end==length:return locator
    result={**locator,'locator_content_scope':'explicit_partial_range'}
    if locator.get('cells'):
        cells=[];required=[];headers=set(locator.get('table_structure',{}).get('header_rows',[]))
        for cell in locator['cells']:
            a=cell.get('start_cp');b=cell.get('end_cp')
            if type(a) is not int or type(b) is not int:continue
            if cell.get('row') in headers and not (start<=a and b<=end):required.append({'start_cp':a,'end_cp':b,'relation':'table_header'})
            if a<end and b>start:
                base={key:cell[key] for key in ('row','column','rowspan','colspan','bbox','start_cp','end_cp') if key in cell}
                left=max(a,start);right=min(b,end)
                base.update(excerpt=cell.get('text','')[left-a:right-a],excerpt_start_cp=left,excerpt_end_cp=right,
                            cell_text_scope='complete_cell' if left==a and right==b else 'partial_cell')
                cells.append(base)
        result['cells']=cells;result['required_context_ranges']=required
        result['table_structure']={**{k:v for k,v in locator.get('table_structure',{}).items() if k not in ('text','cells')},'cell_scope':'requested_range_only'}
    if locator.get('formulas'):
        result['formulas']=[{'interpretation':'partial_block_requires_original_formula_view'} for _ in locator['formulas']]
    return result
