"""Native, editable Word three-line tables shared by standalone and thesis export."""
import io
import math
import re
from functools import lru_cache
from pathlib import Path
import unicodedata
from docx import Document
from docx.shared import Mm, Pt
from docx.oxml import OxmlElement
from docx.oxml.ns import qn


def _border(parent, name, value='nil', size=0):
    element = OxmlElement('w:'+name)
    element.set(qn('w:val'), value)
    if size:
        element.set(qn('w:sz'), str(size))
        element.set(qn('w:color'), '000000')
    parent.append(element)


def unindent(paragraph):
    paragraph.paragraph_format.first_line_indent = Mm(0)
    ind = paragraph._p.get_or_add_pPr().find(qn('w:ind'))
    if ind is not None:
        ind.set(qn('w:firstLineChars'),'0')


def table_column_weights(rows, columns, requested=None):
    if requested is not None:
        if not isinstance(requested,list) or len(requested)!=columns or any(
                isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or value<=0
                for value in requested):
            raise ValueError('表格列宽比例无效')
        return [float(value) for value in requested]
    preferred=[[] for _ in range(columns)]
    occupied=set()
    for i,row in enumerate(rows):
        j=0
        for cell in row.get('content',[]):
            while (i,j) in occupied:j+=1
            attrs=cell.get('attrs',{});span=max(1,int(attrs.get('colspan',1)))
            widths=attrs.get('colwidth')
            if isinstance(widths,list) and len(widths)==span and all(
                    not isinstance(value,bool) and isinstance(value,(int,float)) and math.isfinite(value) and value>0
                    for value in widths):
                for offset,value in enumerate(widths):
                    if j+offset<columns:preferred[j+offset].append(float(value))
            for r in range(i,i+max(1,int(attrs.get('rowspan',1)))):
                for c in range(j,min(columns,j+span)):occupied.add((r,c))
            j+=span
    if all(preferred):return [sum(values)/len(values) for values in preferred]

    def text(node):
        if node.get('type')=='text':return str(node.get('text',''))
        if node.get('type')=='hardBreak':return '\n'
        return ''.join(text(child) for child in node.get('content',[]))

    observed=[[] for _ in range(columns)]
    tokens=[[] for _ in range(columns)]
    occupied.clear()
    for i,row in enumerate(rows):
        j=0
        for cell in row.get('content',[]):
            while (i,j) in occupied:j+=1
            attrs=cell.get('attrs',{});span=max(1,int(attrs.get('colspan',1)))
            value=text(cell)
            units=sum(1.0 if unicodedata.east_asian_width(char) in ('F','W') else 0.55 for char in value)
            longest=max((len(token)*.55 for token in re.findall(r'[A-Za-z_][A-Za-z0-9_]*(?:\([0-9, ]+\))?',value)),default=0)
            per_column=max(1.0,units/span)
            for column in range(j,min(columns,j+span)):
                observed[column].append(per_column)
                tokens[column].append(longest/span)
            for r in range(i,i+max(1,int(attrs.get('rowspan',1)))):
                for c in range(j,j+span):occupied.add((r,c))
            j+=span
    result=[]
    for column,values in enumerate(observed):
        values.sort()
        typical=values[min(len(values)-1,int((len(values)-1)*0.75))] if values else 6
        result.append(max(2.5,min(30.0,typical),min(30.0,max(tokens[column],default=0)+1)))
    return result


@lru_cache(maxsize=1)
def _table_latin_font():
    from PIL import ImageFont
    for path in ('C:/Windows/Fonts/times.ttf','/usr/share/fonts/truetype/msttcorefonts/Times_New_Roman.ttf',
                 '/usr/share/fonts/truetype/liberation2/LiberationSerif-Regular.ttf'):
        if Path(path).is_file():return ImageFont.truetype(path,1000)
    return None


def table_column_widths(rows, columns, available_mm, requested=None, font_size=10.5):
    """Fit content weights with readable physical minima and intact identifiers."""
    weights=table_column_weights(rows,columns,requested)
    explicit=requested is not None or all(
        isinstance(cell.get('attrs',{}).get('colwidth'),list)
        for row in rows for cell in row.get('content',[]))
    if explicit:
        return [available_mm*w/sum(weights) for w in weights]
    minima=[min(5,max(3,w))*float(font_size)*25.4/72+4 for w in weights]
    font=_table_latin_font();occupied=set()
    def text(node):
        return str(node.get('text','')) if node.get('type')=='text' else ''.join(text(c) for c in node.get('content',[]))
    for i,row in enumerate(rows):
        j=0
        for cell in row.get('content',[]):
            while (i,j) in occupied:j+=1
            attrs=cell.get('attrs',{});span=max(1,int(attrs.get('colspan',1)))
            tokens=re.findall(r'[A-Za-z_][A-Za-z0-9_]*(?:\([0-9, ]+\))?',text(cell))
            longest=max(((font.getlength(t)/1000 if font else len(t)*.55) for t in tokens),default=0)
            needed=min(50,longest*float(font_size)*25.4/72+4)/span
            for c in range(j,min(columns,j+span)):minima[c]=max(minima[c],needed)
            for r in range(i,i+max(1,int(attrs.get('rowspan',1)))):
                for c in range(j,j+span):occupied.add((r,c))
            j+=span
    if sum(minima)>=available_mm:
        return [available_mm*w/sum(minima) for w in minima]
    spare=available_mm-sum(minima)
    return [minimum+spare*w/sum(weights) for minimum,w in zip(minima,weights)]


def wrap_technical_cell(paragraph, width_mm, font_size):
    """Insert native line breaks at token boundaries, preserving cell text."""
    if len(paragraph.runs)!=1 or len(paragraph._p.findall(qn('w:r')))!=1:return
    run=paragraph.runs[0];value=run.text
    if len(value)<10 or not re.search(r'[A-Za-z]',value):return
    font=_table_latin_font();capacity=max(1,(width_mm-5)*72/25.4)
    def measure(token):
        if any(unicodedata.east_asian_width(c) in ('F','W') for c in token):
            return sum(1 if unicodedata.east_asian_width(c) in ('F','W') else .55 for c in token)*font_size
        return (font.getlength(token)/1000 if font else len(token)*.55)*font_size
    lines=[]
    for original in value.split('\n'):
        line='';used=0
        for token in re.findall(r'[A-Za-z_][A-Za-z0-9_]*(?:\([0-9, ]+\))?|\s+|.',original):
            size=measure(token)
            if line and used+size>capacity:lines.append(line);line='';used=0
            line+=token;used+=size
        lines.append(line)
    run.text='\n'.join(lines)


def add_caption(doc, text):
    paragraph = doc.add_paragraph(text)
    paragraph.alignment = 1
    unindent(paragraph)
    paragraph.paragraph_format.keep_with_next = True
    paragraph.paragraph_format.space_after = Pt(6)
    return paragraph


def header_row_count(rows):
    """Only a contiguous prefix of complete header rows can repeat in Word."""
    count=0
    for row in rows:
        cells=row.get('content',[])
        if not cells or not all(cell.get('type')=='tableHeader' for cell in cells):break
        count+=1
    return count


def style_three_line(table, outer_rule_points=1.5, header_rule_points=.75, *, header_rows=None,
                     font_size=10.5, page_height_mm=247, preserve_layout=False):
    from docx.table import _Cell
    outer_size=round(float(outer_rule_points)*8)
    header_size=round(float(header_rule_points)*8)
    raw_rows=list(table._tbl.tr_lst)
    if header_rows is None:
        header_rows=0
        for row in raw_rows:
            flags=row.get_or_add_trPr().findall(qn('w:tblHeader'))
            if not any(flag.get(qn('w:val'),'true') not in ('0','false','off') for flag in flags):break
            header_rows+=1
        header_rows=header_rows or min(1,len(raw_rows))
    if type(header_rows) is not int or not 0<=header_rows<=len(raw_rows):raise ValueError('连续表头行数无效')
    table.style='Normal Table';table.alignment=1
    props=table._tbl.tblPr
    for previous in list(props.findall(qn('w:tblBorders'))):props.remove(previous)
    borders=OxmlElement('w:tblBorders')
    for name in ('top','bottom','left','right','insideH','insideV'):
        _border(borders,name,'single' if name in ('top','bottom') else 'nil',outer_size if name in ('top','bottom') else 0)
    props.append(borders)
    usable=max(1,float(page_height_mm)*72/25.4-24)
    for i,row in enumerate(raw_rows):
        row_props=row.get_or_add_trPr()
        for name in ('tblHeader','cantSplit'):
            for previous in list(row_props.findall(qn('w:'+name))):row_props.remove(previous)
        if i<header_rows:row_props.append(OxmlElement('w:tblHeader'))
        height=0
        # Visit actual XML cells once. row.cells aliases vertically merged cells
        # and would overwrite their first-row borders and text formatting.
        for tc in row.tc_lst:
            cell=_Cell(tc,table)
            width_mm=float(cell.width)/36000 if cell.width else 150/max(1,len(row.tc_lst))
            capacity=max(1,(width_mm-4)*72/25.4/float(font_size))
            lines=sum(max(1,math.ceil(sum(1 if unicodedata.east_asian_width(c) in ('F','W') else .55 for c in part)/capacity))
                      for part in cell.text.split('\n'))
            height=max(height,lines*float(font_size)*1.15+4)
            cell.vertical_alignment=1
            cp=tc.get_or_add_tcPr()
            for previous in list(cp.findall(qn('w:tcBorders'))):cp.remove(previous)
            cb=OxmlElement('w:tcBorders')
            for name in ('top','bottom','left','right','insideH','insideV'):
                size=outer_size if name=='top' and i==0 or name=='bottom' and i==len(raw_rows)-1 else header_size if name=='bottom' and i==header_rows-1 else 0
                # An explicit nil on every body cell suppresses Word's
                # bottom rule at an automatic page boundary. Inherit the
                # table edge there; insideH already suppresses internal rules.
                if not size and i>=header_rows and name in ('top','bottom'):continue
                _border(cb,name,'single' if size else 'nil',size)
            cp.append(cb)
            for shading in list(cp.findall(qn('w:shd'))):cp.remove(shading)
            for paragraph in cell.paragraphs:
                if not preserve_layout:paragraph.alignment=1 if i<header_rows else 0
                unindent(paragraph)
                # Let Word paginate data rows; never chain a whole table.
                paragraph.paragraph_format.keep_with_next=i<header_rows
                paragraph.paragraph_format.keep_together=False
                paragraph.paragraph_format.page_break_before=False
                props_p=paragraph._p.get_or_add_pPr()
                wrap=props_p.find(qn('w:wordWrap'))
                if wrap is None:
                    wrap=OxmlElement('w:wordWrap');wrap.set(qn('w:val'),'0');props_p.append(wrap)
                if not preserve_layout:
                    paragraph.paragraph_format.space_before=Pt(2)
                    paragraph.paragraph_format.space_after=Pt(2)
                    paragraph.paragraph_format.line_spacing=1.15
                    for run in paragraph.runs:
                        if i<header_rows:run.bold=True
                        elif run.bold is None:run.bold=False
        # An oversized row must be allowed to flow across pages.
        if height<=usable:row_props.append(OxmlElement('w:cantSplit'))


def table_document(spec,table_format=None):
    doc = Document()
    section = doc.sections[0]
    section.page_width, section.page_height = Mm(210), Mm(297)
    section.left_margin = section.right_margin = Mm(25)
    normal = doc.styles['Normal']
    normal.font.name, normal.font.size = 'Times New Roman', Pt(10.5)
    normal.element.get_or_add_rPr().get_or_add_rFonts().set(qn('w:eastAsia'),'宋体')
    add_caption(doc,spec['title'])
    table = doc.add_table(rows=len(spec['rows'])+1,cols=len(spec['headers']))
    for i, row in enumerate([spec['headers']]+spec['rows']):
        for j, value in enumerate(row):
            table.cell(i,j).text = str(value)
    table_format=table_format or {}
    widths=table_column_widths(table_node(spec)['content'],len(spec['headers']),section.page_width.mm-section.left_margin.mm-section.right_margin.mm,
        font_size=table_format.get('font_size',10.5))
    table.autofit=False
    for column,width in zip(table.columns,widths):column.width=Mm(width)
    for row in table.rows:
        for cell,width in zip(row.cells,widths):cell.width=Mm(width)
    style_three_line(table,table_format.get('outer_rule_points',1.5),table_format.get('header_rule_points',.75),font_size=table_format.get('font_size',10.5))
    for row in table.rows:
        for cell in row.cells:
            for paragraph in cell.paragraphs:
                wrap_technical_cell(paragraph,float(cell.width)/36000,float(table_format.get('font_size',10.5)))
                for run in paragraph.runs:
                    run.font.size=Pt(table_format.get('font_size',10.5))
                    run.font.name=table_format.get('latin_font','Times New Roman')
                    run._r.get_or_add_rPr().get_or_add_rFonts().set(qn('w:eastAsia'),table_format.get('font','宋体'))
    if spec.get('note'):
        keep_note_with_table(table)
        doc.add_paragraph('注：'+spec['note'])
    output = io.BytesIO()
    doc.save(output)
    return output.getvalue()


def keep_note_with_table(table):
    if not table.rows:return
    for cell in table.rows[-1].cells:
        for paragraph in cell.paragraphs:paragraph.paragraph_format.keep_with_next=True


def table_node(spec, artifact_id=None):
    from . import db
    attrs = {'nodeId':db.uid(),'tableStyle':'three-line','caption':spec['title'],'note':spec.get('note','')}
    if artifact_id:
        attrs['artifactId'] = artifact_id
    return {'type':'table','attrs':attrs,'content':[
        {'type':'tableRow','content':[
            {'type':'tableHeader' if i == 0 else 'tableCell','content':[
                {'type':'paragraph','content':[{'type':'text','text':str(value)}]} if str(value) else {'type':'paragraph'}
            ]} for value in row
        ]} for i,row in enumerate([spec['headers']]+spec['rows'])
    ]}
