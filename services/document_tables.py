"""Geometry-backed table cells. Native and OCR adapters share this contract."""
import re, math
from statistics import median

SCHEMA='document.table.v1'

def rows_from_words(words):
    rows=[]
    for word in sorted(words,key=lambda w:(w['top'],w['x0'])):
        height=max(1,word['bottom']-word['top'])
        target=next((r for r in reversed(rows[-4:]) if abs(median(w['top'] for w in r)-word['top'])<=height*.45),None)
        if target is None:rows.append([word])
        else:target.append(word)
    return [sorted(row,key=lambda w:w['x0']) for row in rows]


def infer_table(words,bbox,caption=''):
    rows=rows_from_words(words)
    if len(rows)<3:return None
    height=median(max(1,w['bottom']-w['top']) for w in words)
    gaps=[]
    for row in rows:
        gaps.append([(a['x1'],b['x0']) for a,b in zip(row,row[1:]) if b['x0']-a['x1']>max(3,height*.55)])
    points=sorted({x for gs in gaps for pair in gs for x in pair})
    threshold=max(2,math.ceil(len(rows)*.42));runs=[];run=[]
    for a,b in zip(points,points[1:]):
        mid=(a+b)/2;count=sum(any(left<mid<right for left,right in gs) for gs in gaps)
        if count>=threshold:run.append((count,a,b))
        elif run:runs.append(run);run=[]
    if run:runs.append(run)
    cuts=[]
    for run in runs:
        peak=max(v[0] for v in run);strong=[v for v in run if v[0]==peak]
        cuts.append((min(v[1] for v in strong)+max(v[2] for v in strong))/2)
    if not cuts or len(cuts)>20:return None
    bounds=[bbox[0],*cuts,bbox[2]];grid=[];cells=[]
    for row in rows:
        line=[]
        for col,(a,b) in enumerate(zip(bounds,bounds[1:])):
            ws=[w for w in row if a<=(w['x0']+w['x1'])/2<=b]
            text=' '.join(w['text'] for w in ws)
            text=re.sub(r'(?<=[\u4e00-\u9fff]) +(?=[\u4e00-\u9fff，。；：、（）])','',text)
            line.append({'text':text,'bbox':[min(w['x0'] for w in ws),min(w['top'] for w in ws),max(w['x1'] for w in ws),max(w['bottom'] for w in ws)] if ws else None})
        # Wrapped text without a new numeric observation belongs to the previous row.
        numeric=lambda t:bool(re.fullmatch(r'[-+]?\d+(?:[.,]\d+)?\s*%?',t.strip()))
        if grid and not any(numeric(c['text']) for c in line[1:]) and any(numeric(c['text']) for c in grid[-1][1:]) and not any(re.search(r'proof|generation|verification|^cm:',c['text'],re.I) for c in line):
            for old,new in zip(grid[-1],line):
                if new['text']:
                    old['text']+='\n'+new['text']
                    if old['bbox'] and new['bbox']:old['bbox']=[min(old['bbox'][0],new['bbox'][0]),min(old['bbox'][1],new['bbox'][1]),max(old['bbox'][2],new['bbox'][2]),max(old['bbox'][3],new['bbox'][3])]
                    elif new['bbox']:old['bbox']=new['bbox']
        else:grid.append(line)
    density=sum(bool(c['text']) for row in grid for c in row)/(len(grid)*len(bounds[:-1]))
    if density<.45:return None
    text='';headers=[]
    for r,row in enumerate(grid):
        if r and text:text+='\n'
        if not any(re.fullmatch(r'[-+]?\d+(?:[.,]\d+)?\s*%?',c['text'].strip()) for c in row[1:]):headers.append(r)
        for c,cell in enumerate(row):
            if c:text+=' | '
            start=len(text);text+=cell['text']
            cells.append({'row':r,'column':c,'rowspan':1,'colspan':1,'text':cell['text'],'bbox':cell['bbox'],'start_cp':start,'end_cp':len(text)})
    return {'schema':SCHEMA,'text':text,'bbox':list(bbox),'cells':cells,'rows':len(grid),'columns':len(bounds)-1,'header_rows':headers,'caption':caption,'verification':'geometry_candidate_requires_original_review'}


def ocr_table(lines,bbox):
    words=[]
    for line in lines:
        if line.get('words'):
            for w in line['words']:
                b=w.get('box',{});words.append({'text':w['text'],'x0':b['x'],'x1':b['x']+b['width'],'top':b['y'],'bottom':b['y']+b['height']})
        else:
            box=line.get('bbox')
            if box:words.append({'text':line.get('text',''),'x0':box[0],'x1':box[2],'top':box[1],'bottom':box[3]})
    return infer_table(words,bbox) if words else None

def html_table(body):
    from html.parser import HTMLParser
    class TableParser(HTMLParser):
        def __init__(self):super().__init__(convert_charrefs=True);self.rows=[];self.cell=None;self.row=[];self.ignored=0;self.caption=[];self.in_caption=False
        def handle_starttag(self,tag,attrs):
            values=dict(attrs)
            if tag in ('script','style'):self.ignored+=1
            if tag=='tr':self.row=[]
            elif tag in ('td','th'):
                try:rs=int(values.get('rowspan',1));cs=int(values.get('colspan',1))
                except (ValueError,TypeError):raise ValueError('表格合并单元格范围无效')
                if not 1<=rs<=1000 or not 1<=cs<=1000:raise ValueError('表格合并范围过大')
                self.cell={'text':'','rowspan':rs,'colspan':cs,'header':tag=='th'}
            elif tag=='br' and self.cell:self.cell['text']+='\n'
            elif tag=='caption':self.in_caption=True
        def handle_endtag(self,tag):
            if tag in ('script','style'):self.ignored=max(0,self.ignored-1)
            elif tag in ('td','th') and self.cell is not None:self.row.append(self.cell);self.cell=None
            elif tag=='tr' and self.row:self.rows.append(self.row);self.row=[]
            elif tag=='caption':self.in_caption=False
        def handle_data(self,data):
            if self.ignored:return
            if self.cell is not None:self.cell['text']+=data
            if self.in_caption:self.caption.append(data)
    if not isinstance(body,str) or len(body)>2_000_000:raise ValueError('表格HTML无效或过大')
    parser=TableParser();parser.feed(body)
    if not parser.rows:return None
    cells=[];occupied=set();width=0;headers=[];text=''
    for r,row in enumerate(parser.rows):
        c=0
        if all(cell['header'] for cell in row):headers.append(r)
        if r:text+='\n'
        for item in row:
            while (r,c) in occupied:c+=1
            if c:text+=' | '
            start=len(text);value=item['text'].strip();text+=value
            cell={k:v for k,v in item.items() if k!='header'};cell.update(row=r,column=c,text=value,bbox=None,start_cp=start,end_cp=len(text));cells.append(cell)
            occupied.update((rr,cc) for rr in range(r,r+item['rowspan']) for cc in range(c,c+item['colspan']))
            c+=item['colspan'];width=max(width,c)
    return {'schema':SCHEMA,'text':text,'cells':cells,'rows':len(parser.rows),'columns':width,'header_rows':headers,'caption':''.join(parser.caption),'raw_html':body,'verification':'provider_candidate_requires_original_review'}
