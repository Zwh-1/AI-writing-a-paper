"""Logical text and Markdown blocks with exact source character ranges."""
import re


def blocks(text,markdown=False):
    lines=list(re.finditer(r'.*(?:\n|$)',text));result=[];headings={};start=None;end=None;fence=None;fence_start=None
    def add(a,b,kind='paragraph',**extra):
        if b>a and text[a:b].strip():
            value=text[a:b];table=markdown_table(value) if markdown and kind=='paragraph' else None
            result.append({'start':a,'end':b,'kind':'table' if table else kind,'heading_path':[headings[k] for k in sorted(headings)],
                           **({'table_structure':table['structure'],'cells':table['cells'],'issues':table['issues']} if table else {}),**extra})
    def flush():
        nonlocal start,end
        if start is not None:add(start,end)
        start=end=None
    for line in lines:
        value=line.group();stripped=value.strip()
        marker=re.match(r'^\s*(`{3,}|~{3,})',value) if markdown else None
        if fence:
            if marker and marker[1][0]==fence[0] and len(marker[1])>=len(fence) and not stripped[len(marker[1]):].strip():
                add(fence_start,line.end(),block_role='code');fence=None;fence_start=None
            continue
        if marker:
            flush();fence=marker[1];fence_start=line.start();continue
        heading=re.match(r'^ {0,3}(#{1,6})[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$',value.rstrip('\r\n')) if markdown else None
        if heading:
            flush();level=len(heading[1]);headings={k:v for k,v in headings.items() if k<level};headings[level]=heading[2].strip()
            add(line.start(),line.end(),'heading',level=level);continue
        if not stripped:flush();continue
        if re.match(r'^\s*(?:[-*+]\s+|\d+[.)]\s+)',value):
            flush();add(line.start(),line.end(),block_role='list_item');continue
        if start is None:start=line.start()
        end=line.end()
    if fence:
        add(fence_start,len(text),block_role='code',issues=['unclosed_code_fence'])
    flush()
    return result


def pages(text,markdown=False,target=12000):
    source=blocks(text,markdown);groups=[];group=[];start=0
    for block in source:
        if group and block['end']-start>target:
            groups.append(group);group=[]
        if not group:start=block['start']
        group.append(block)
    if group:groups.append(group)
    for number,group in enumerate(groups,1):
        a=0 if number==1 else group[0]['start'];b=groups[number][0]['start'] if number<len(groups) else len(text)
        # Gaps between blocks remain in the exact extraction view.
        yield {'number':number,'text':text[a:b], 'blocks':[{**block,'start':block['start']-a,'end':block['end']-a} for block in group],
               'origin':'native_extraction','physical_page':False,'parser_contract':'text-structure-v2'}


def markdown_table(text):
    lines=[line for line in re.finditer(r'.+(?:\n|$)',text) if line.group().strip()]
    def cells(line):
        raw=line.group().rstrip('\r\n');a=1 if raw.lstrip().startswith('|') else 0
        offset=len(raw)-len(raw.lstrip()) if a else 0
        raw=raw[offset:];a=1 if raw.startswith('|') else 0
        b=len(raw.rstrip())-1 if raw.rstrip().endswith('|') else len(raw)
        # Match positions in the original row, including its optional outer pipe.
        separators=[a-1]+[m.start() for m in re.finditer(r'(?<!\\)\|',raw) if a<=m.start()<b]+[b]
        result=[]
        for left,right in zip(separators,separators[1:]):
            start=left+1 if left>=0 else 0;value=raw[start:right]
            trim=len(value)-len(value.lstrip());value=value.strip()
            cp=line.start()+offset+start+trim
            result.append((value,cp,cp+len(value)))
        return result
    if len(lines)<2:return None
    head=cells(lines[0]);delimiter=cells(lines[1])
    if len(head)<2 or len(head)!=len(delimiter) or not all(re.fullmatch(r':?-{3,}:?',c[0]) for c in delimiter):return None
    result=[];issues=[]
    for row,line in enumerate([lines[0],*lines[2:]]):
        row_cells=cells(line)
        if len(row_cells)!=len(head):issues.append('ragged_table_row')
        for column,(value,start,end) in enumerate(row_cells):result.append({'row':row,'column':column,'rowspan':1,'colspan':1,'text':value,'start_cp':start,'end_cp':end})
    return {'structure':{'schema':'document.table.v2','rows':len(lines)-1,'columns':len(head),'header_rows':[0],
                         'header_basis':'markdown_delimiter','verification':'source_structure_not_semantic_approval'},
            'cells':result,'issues':list(dict.fromkeys(issues))}
