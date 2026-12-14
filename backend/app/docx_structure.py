"""Read OOXML blocks, preserving table grids, heading inheritance and math."""
import hashlib
import io
import re
from lxml import etree
from docx import Document
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph
from docx.table import Table, _Cell

W='http://schemas.openxmlformats.org/wordprocessingml/2006/main'
M='http://schemas.openxmlformats.org/officeDocument/2006/math'


def inline_text(element):
    # Deleted revisions, field instructions and floating textboxes are separate
    # streams. Hyperlinks and inline content controls remain in document order.
    def read(node):
        local=node.tag.rsplit('}',1)[-1] if isinstance(node.tag,str) else ''
        if local in ('del','moveFrom','txbxContent','instrText'):return ''
        if node.tag in (qn('w:t'),qn('m:t')):return node.text or ''
        if node.tag==qn('w:tab'):return '\t'
        if node.tag in (qn('w:br'),qn('w:cr')):return '\n'
        return ''.join(read(child) for child in node)
    return read(element)


def heading_level(paragraph):
    properties=paragraph._p.pPr
    direct=properties.find(qn('w:outlineLvl')) if properties is not None else None
    if direct is not None:
        value=int(direct.get(qn('w:val'),'9'))
        return value+1 if 0<=value<=8 else None
    style=paragraph.style;seen=set()
    while style is not None and style.style_id not in seen:
        seen.add(style.style_id)
        properties=style.element.find(qn('w:pPr'))
        value=properties.find(qn('w:outlineLvl')) if properties is not None else None
        if value is not None:
            level=int(value.get(qn('w:val'),'9'))
            return level+1 if 0<=level<=8 else None
        match=re.fullmatch(r'(?:Heading|标题)\s*(\d+)',style.name or '',re.I)
        if match:return int(match[1])
        style=style.base_style
    return None


def numbering(paragraph):
    containers=[paragraph._p.pPr];style=paragraph.style;seen=set()
    while style is not None and style.style_id not in seen:
        seen.add(style.style_id);containers.append(style.element.find(qn('w:pPr')));style=style.base_style
    for properties in containers:
        num=properties.find(qn('w:numPr')) if properties is not None else None
        if num is None:continue
        identity=num.find(qn('w:numId'));level=num.find(qn('w:ilvl'))
        if identity is not None and identity.get(qn('w:val'))!='0':
            return {'num_id':identity.get(qn('w:val')),'level':int(level.get(qn('w:val'),'0')) if level is not None else 0,
                    'basis':'declared_ooxml_numbering','rendered_marker':'not_inferred'}
    return None


def table_data(table):
    cells=[];active={};rows=[];headers=[];issues=[]
    grid=table._tbl.find(qn('w:tblGrid'));columns=len(grid) if grid is not None else 0
    for r,tr in enumerate(table._tbl.findall(qn('w:tr'))):
        properties=tr.find(qn('w:trPr'))
        before=properties.find(qn('w:gridBefore')) if properties is not None else None
        column=int(before.get(qn('w:val'),'0')) if before is not None else 0
        header=properties.find(qn('w:tblHeader')) if properties is not None else None
        if header is not None and header.get(qn('w:val'),'1').lower() not in ('0','false','off'):headers.append(r)
        row={};next_active={}
        for tc in tr.findall(qn('w:tc')):
            prop=tc.find(qn('w:tcPr'))
            span=prop.find(qn('w:gridSpan')) if prop is not None else None
            colspan=max(1,int(span.get(qn('w:val'),'1'))) if span is not None else 1
            if not 0<=column<=1000 or column+colspan>1000 or columns>1000:raise ValueError('Word表格列跨度异常，请核对原件')
            merge=prop.find(qn('w:vMerge')) if prop is not None else None
            continuation=merge is not None and merge.get(qn('w:val'),'continue')=='continue'
            owner=active.get(column) if continuation else None
            if owner is not None and owner['colspan']==colspan:
                owner['rowspan']+=1
                for c in range(column,column+colspan):next_active[c]=owner
            else:
                if continuation:issues.append('unresolved_cell_merge')
                cell=_Cell(tc,table);parts=[];nested=[]
                for child in tc:
                    if child.tag==qn('w:p'):
                        value=inline_text(child)
                        if value:parts.append(value)
                    elif child.tag==qn('w:tbl'):
                        value=table_data(Table(child,cell));nested.append(value)
                        parts.append(value['text'])
                owner={'row':r,'column':column,'rowspan':1,'colspan':colspan,'text':'\n'.join(parts),'nested_tables':nested}
                cells.append(owner);row[column]=owner
                if merge is not None:
                    for c in range(column,column+colspan):next_active[c]=owner
            column+=colspan
        columns=max(columns,column);rows.append(row);active=next_active
    text=''
    for r,row in enumerate(rows):
        if r:text+='\n'
        for column in range(columns):
            if column:text+=' | '
            cell=row.get(column)
            if cell:
                cell['start_cp']=len(text);text+=cell['text'];cell['end_cp']=len(text)
    return {'schema':'document.table.v2','text':text,'cells':cells,'rows':len(rows),'columns':columns,
            'header_rows':headers,'header_basis':'explicit_ooxml' if headers else 'not_declared',
            'issues':list(dict.fromkeys(issues)),'verification':'source_structure_not_semantic_approval'}


def extract_docx(data):
    doc=Document(io.BytesIO(data));text='';blocks=[];headings={}
    def append(value,**metadata):
        nonlocal text
        if not value.strip():return
        start=len(text);text+=value+'\n\n'
        blocks.append({'start':start,'end':len(text),'heading_path':[headings[k] for k in sorted(headings)],**metadata})
    def visit(container):
        for element in container:
            if element.tag in (qn('w:ins'),qn('w:moveTo'),qn('w:customXml')):
                yield from visit(element)
            elif element.tag==qn('w:sdt'):
                content=element.find(qn('w:sdtContent'))
                if content is not None:yield from visit(content)
            elif element.tag in (qn('w:p'),qn('w:tbl')):yield element
    for index,element in enumerate(visit(doc.element.body),1):
        if element.tag==qn('w:tbl'):
            value=table_data(Table(element,doc))
            append(value['text'],kind='table',paragraph=index,table_structure={k:v for k,v in value.items() if k not in ('text','cells','issues')},cells=value['cells'],issues=value['issues'])
            continue
        paragraph=Paragraph(element,doc);value=inline_text(element);level=heading_level(paragraph)
        kind='heading' if level else 'paragraph';style=paragraph.style.name if paragraph.style else ''
        if re.search(r'caption|题注',style,re.I) or re.match(r'^\s*(?:[图表]\s*\d|Table\s+\d|Fig(?:ure)?[. ]+\d)',value,re.I):kind='caption';level=None
        if level and value.strip():
            headings={k:v for k,v in headings.items() if k<level};headings[level]=value
        formulas=[{'omml':etree.tostring(node,encoding='unicode'),'text':inline_text(node),
                   'interpretation':'native_math_requires_original_review'} for node in element.iter(qn('m:oMath'))]
        references=[{'kind':'footnote' if node.tag==qn('w:footnoteReference') else 'endnote','note_id':node.get(qn('w:id'))}
                    for node in element.iter() if node.tag in (qn('w:footnoteReference'),qn('w:endnoteReference'))]
        list_structure=numbering(paragraph)
        append(value,kind=kind,paragraph=index,level=level,style_name=style,
               block_role='list_item' if list_structure and not level else kind,list_structure=list_structure,formulas=formulas,note_references=references,
               issues=['formula_needs_original_review'] if formulas else [])
        for drawing in element.iter():
            if etree.QName(drawing).localname!='blip':continue
            rid=drawing.get(qn('r:embed'))
            if not rid or rid not in doc.part.rels:continue
            relation=doc.part.rels[rid]
            if relation.is_external:continue
            part=relation.target_part
            append('[图片区域，需对照原件查看]',kind='figure',paragraph=index,
                   figure_structure={'relationship_id':rid,'part':str(part.partname),'sha256':hashlib.sha256(part.blob).hexdigest()},
                   issues=['figure_requires_original_view'])
    from .docx_reading import extra_blocks
    for extra in extra_blocks(data):
        append(extra['text'],heading_path=[extra['kind'],extra['note_id']],**{k:v for k,v in extra.items() if k!='text'})
    page={'number':1,'text':text,'blocks':blocks,'origin':'ooxml_structure','physical_page':False,'parser_contract':'docx-structure-v2'}
    from .document_context import enrich
    enrich([page])
    return page
