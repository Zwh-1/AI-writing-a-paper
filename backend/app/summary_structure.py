"""Compact source structure carried alongside original text in summary requests."""
def describe(units):
    from . import db
    descriptors=[];offset=0
    for index,unit in enumerate(units):
        if index:offset+=2
        locator=unit['locator'];text=unit['text'];end=offset+len(text)
        value={'unit_id':unit['id'],'block_id':locator.get('block_id'),'char_start':offset,'char_end':end,
               'kind':unit['kind'],'origin':unit.get('origin'),
               'issues':db.loads(unit.get('issues','[]'),[]) if isinstance(unit.get('issues','[]'),str) else unit.get('issues',[]),
               'semantic_support':'not_assessed','heading_path':db.loads(unit['heading_path'],[]) if isinstance(unit['heading_path'],str) else unit['heading_path'],
               'section_role':locator.get('section_role'),'block_role':locator.get('block_role'),
               'context_links':locator.get('context_links',[]),
               'observation_scope':locator.get('observation_scope') or locator.get('observation_locator',{}).get('transcription_scope'),
               'source_issues':locator.get('source_issues',[]),
               'original_image_review_required':unit.get('origin') in ('windows_ocr','unverified_image_transcript','visual_transcription')}
        if locator.get('table_structure'):
            table=locator['table_structure'];headers=set(table.get('header_rows',[]))
            value['table']={key:table[key] for key in ('rows','columns','header_rows','header_basis','caption') if key in table}
            value['table']['merged_cells']=[{key:c[key] for key in ('row','column','rowspan','colspan') if key in c} for c in locator.get('cells',[]) if c.get('rowspan',1)>1 or c.get('colspan',1)>1]
            value['table']['header_cells']=[{'row':c['row'],'column':c['column'],'rowspan':c.get('rowspan',1),'colspan':c.get('colspan',1),
                'text':c.get('text',''),'source_start':offset+c['start_cp'],'source_end':offset+c['end_cp']} for c in locator.get('cells',[]) if c.get('row') in headers and 'start_cp' in c and 'end_cp' in c]
        if locator.get('figure_structure'):value['figure_status']='requires_original_image_review'
        if locator.get('formulas'):value['formula_status']='requires_original_formula_review'
        descriptors.append(value);offset=end
    return descriptors


def scope(part,text,start=None):
    value={**part,'text':text}
    if start is not None:value['char_start']=start
    if 'structures' in part:
        a=value['char_start'];b=a+len(text)
        value['structures']=[{**unit,'text_scope':'complete_unit' if a<=unit['char_start'] and unit['char_end']<=b else 'partial_unit'}
                             for unit in part['structures'] if unit['char_start']<b and unit['char_end']>a]
        if 'source_units' in part:
            selected={unit['unit_id'] for unit in value['structures']}
            value['source_units']=[unit for unit in part['source_units'] if unit['unit_id'] in selected]
        if 'unresolved_structures' in part:value['unresolved_structures']=[unit['kind'] for unit in value['structures'] if unit.get('kind') in ('figure','formula')]
    return value


def boundary(content,start,maximum,structures):
    end=min(len(content),start+maximum)
    if end==len(content):return end
    exact=[unit['char_end'] for unit in structures if start<unit['char_end']<=end]
    if exact:return max(exact)
    # A unit larger than the protocol window remains an explicit partial read.
    import re
    safe=[m.end() for m in re.finditer(r'[。！？.!?](?:[ \t]+|\n|$)|\n\n',content[start:end]) if m.end()>=maximum//2]
    return start+safe[-1] if safe else end
