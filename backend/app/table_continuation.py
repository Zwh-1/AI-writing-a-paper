"""Explicit Word page boundaries and actual PDF continuation captions."""
from copy import deepcopy
import math
import unicodedata
from fastapi import HTTPException


def validate_breaks(rows,breaks):
    if not isinstance(breaks,list) or any(type(x) is not int for x in breaks) or sorted(set(breaks))!=breaks:
        raise HTTPException(422,'续表分页行须为递增且不重复的整数')
    headers=0
    for row in rows:
        if row.get('content') and all(c.get('type')=='tableHeader' for c in row['content']):headers+=1
        else:break
    if breaks and (not headers or any(x<2 or x>len(rows)-headers for x in breaks)):raise HTTPException(422,'续表须有连续表头，分页行是从1开始的数据行，新页从该行开始')
    positions=[headers+x-1 for x in breaks]
    for i,row in enumerate(rows):
        for cell in row.get('content',[]):
            end=i+max(1,int(cell.get('attrs',{}).get('rowspan',1)))
            if any(i<p<end for p in positions):raise HTTPException(422,'续表分页不能穿过纵向合并单元格')
    return headers,positions


def auto_break_rows(rows,column_widths_mm,*,page_height_mm=297,top_margin_mm=25,bottom_margin_mm=25,
                    font_size=12,line_spacing=1.5,three_line=True):
    """Estimate safe Word continuation points for tables that would otherwise overflow."""
    headers,_=validate_breaks(rows,[])
    data_count=len(rows)-headers
    if not headers or data_count<2 or not column_widths_mm:return []
    if any(not isinstance(width,(int,float)) or isinstance(width,bool) or not math.isfinite(width) or width<=0
           for width in column_widths_mm):return []
    if font_size<=0 or line_spacing<=0:return []
    page_height=(page_height_mm-top_margin_mm-bottom_margin_mm)*72/25.4
    if page_height<=0:return []
    leading=font_size*(1.15 if three_line else line_spacing)
    padding=4 if three_line else 2
    caption_height=24
    widths=[max(1,width*72/25.4) for width in column_widths_mm]

    def node_text(node):
        if node.get('type')=='text':return str(node.get('text',''))
        if node.get('type')=='hardBreak':return '\n'
        return ''.join(node_text(child) for child in node.get('content',[]))

    def cell_lines(value,width):
        capacity=max(1.0,(width-4*72/25.4)/max(1.0,font_size))
        lines=0
        for line in value.splitlines() or ['']:
            units=sum(1.0 if unicodedata.east_asian_width(char) in ('F','W') else
                      0.3 if char.isspace() else 0.55 for char in line)
            lines+=max(1,math.ceil(units/capacity))
        return lines

    heights=[];occupied=set()
    for row in rows:
        i=len(heights);j=0;row_height=leading+padding
        for cell in row.get('content',[]):
            while (i,j) in occupied and j<len(widths):j+=1
            if j>=len(widths):break
            attrs=cell.get('attrs',{});span=max(1,int(attrs.get('colspan',1)))
            cell_width=sum(widths[j:min(len(widths),j+span)])
            row_height=max(row_height,cell_lines(node_text(cell),cell_width)*leading+padding)
            for r in range(i,i+max(1,int(attrs.get('rowspan',1)))):
                for c in range(j,min(len(widths),j+span)):occupied.add((r,c))
            j+=span
        heights.append(row_height)
    repeated_header=sum(heights[:headers])
    total=caption_height+sum(heights)
    if total<=page_height*0.95:return []
    target=min(page_height-font_size*2,max(page_height*0.9,caption_height+repeated_header+font_size*2))
    breaks=[];used=caption_height+repeated_header;rows_in_segment=0;position=headers
    while position<len(rows):
        height=heights[position]
        if rows_in_segment and used+height>target:
            boundary=position
            changed=True
            while changed:
                changed=False
                for start,row in enumerate(rows):
                    for cell in row.get('content',[]):
                        end=start+max(1,int(cell.get('attrs',{}).get('rowspan',1)))
                        if start<boundary<end:
                            boundary=end;changed=True
            value=boundary-headers+1
            if boundary<len(rows) and 2<=value<=data_count and (not breaks or value>breaks[-1]):
                breaks.append(value)
                used=caption_height+repeated_header+sum(heights[position:boundary])
                rows_in_segment=boundary-position
                position=boundary
                continue
        used+=height;rows_in_segment+=1;position+=1
    if breaks:
        last_start=headers+breaks[-1]-1
        last_height=caption_height+repeated_header+sum(heights[last_start:])
        prior_start=headers+breaks[-2]-1 if len(breaks)>1 else headers
        prior_height=caption_height+repeated_header+sum(heights[prior_start:last_start])
        if last_height<page_height*0.22 and prior_height+sum(heights[last_start:])<=page_height*0.98:
            breaks.pop()
    return breaks


def continuation_breaks(rows,column_widths_mm,requested=None,**layout):
    """Keep explicit user choices, including an explicit request for no breaks."""
    if requested is not None:
        validate_breaks(rows,requested)
        return requested
    # Estimated hard breaks ignore the actual preceding content and can
    # produce empty pages or unlabelled overflow. Native Word pagination
    # repeats the complete header and keeps ordinary rows intact.
    return []


def split_word(doc,table,source_rows,breaks,caption):
    """Render selected data-row boundaries as separate Word tables with continuation captions."""
    from docx.table import Table
    from docx.oxml.ns import qn
    from docx.enum.text import WD_BREAK
    from .paper_tables import add_caption
    headers,positions=validate_breaks(source_rows,breaks)
    if not positions:return table
    original=deepcopy(table._tbl);rows=list(original.findall(qn('w:tr')))
    boundaries=[headers,*positions,len(rows)];last=table
    for index,(start,end) in enumerate(zip(boundaries,boundaries[1:])):
        element=deepcopy(original)
        for row in list(element.findall(qn('w:tr'))):element.remove(row)
        for row in [*rows[:headers],*rows[start:end]]:element.append(deepcopy(row))
        if index==0:
            table._tbl.getparent().replace(table._tbl,element);last=Table(element,table._parent)
        else:
            label=add_caption(doc,caption+'（续）')
            label.paragraph_format.page_break_before=True
            last._tbl.addnext(label._p);label._p.addnext(element)
            last=Table(element,table._parent)
        from .paper_tables import style_three_line
        borders=original.tblPr.find(qn('w:tblBorders'))
        if borders is not None:
            top=borders.find(qn('w:top'));line=rows[max(0,headers-1)].find('.//'+qn('w:tcBorders')+'/'+qn('w:bottom')) if headers else None
            outer=float(top.get(qn('w:sz'),'12'))/8 if top is not None else 1.5
            header=float(line.get(qn('w:sz'),'6'))/8 if line is not None else .75
            style_three_line(last,outer,header,header_rows=headers,preserve_layout=True)
    return last


from reportlab.platypus import Table,Paragraph


class ContinuedTable(Table):
    """Reserve and draw the continuation label on each actual split fragment."""
    continuation=False
    continuation_caption=''
    caption_style=None

    def _caption(self,width):
        if not self.continuation or not self.continuation_caption:return None,0
        paragraph=Paragraph(self.continuation_caption+'（续）',self.caption_style)
        _,height=paragraph.wrap(width,10000)
        return paragraph,height+6

    def wrap(self,availWidth,availHeight):
        width,height=super().wrap(availWidth,availHeight)
        return width,height+self._caption(width)[1]

    def split(self,availWidth,availHeight):
        parts=super().split(availWidth,availHeight-self._caption(availWidth)[1])
        for index,part in enumerate(parts):
            if isinstance(part,ContinuedTable):
                part.continuation=self.continuation or index>0
                part.continuation_caption=self.continuation_caption;part.caption_style=self.caption_style
        return parts

    def drawOn(self,canvas,x,y,_sW=0):
        paragraph,height=self._caption(self._width)
        if paragraph:
            offset=_sW/2 if self.hAlign in ('CENTER',1) else _sW if self.hAlign in ('RIGHT',2) else 0
            paragraph.drawOn(canvas,x+offset,y+self._height+6)
        return super().drawOn(canvas,x,y,_sW)
