"""Verify native TOC caches against actual rendered heading pages."""
import os,re,zipfile
from pathlib import Path
from lxml import etree as E
W='http://schemas.openxmlformats.org/wordprocessingml/2006/main'
NS={'w':W}
def w(name):return '{'+W+'}'+name

def normalized(text):return re.sub(r'[\s\u200b\ufeff]+','',text)

def entries(root):
    rows=[]
    for paragraph in root.iter(w('p')):
        stack=[];preceding=[]
        for element in paragraph.iter():
            if element.tag==w('fldChar'):
                kind=element.get(w('fldCharType'))
                if kind=='begin':stack.append({'code':'','result':False,'nodes':[],'label':''.join(preceding)})
                elif kind=='separate' and stack:stack[-1]['result']=True
                elif kind=='end' and stack:
                    item=stack.pop()
                    match=re.search(r'\bPAGEREF\s+([^\s]+)',item['code'])
                    if match and item['nodes']:rows.append({**item,'bookmark':match[1]})
            elif element.tag==w('instrText') and stack:stack[-1]['code']+=element.text or ''
            elif element.tag==w('t'):
                preceding.append(element.text or '')
                if stack and stack[-1]['result']:stack[-1]['nodes'].append(element)
    return rows

def match_pages(rows,pages):
    lines=[[normalized(line) for line in text.splitlines() if normalized(line)] for text in pages]
    # Match actual heading lines. A TOC row includes a trailing page number and
    # therefore cannot count as its own destination. Permit a two-line title.
    def candidates(label):
        key=normalized(label)
        return [index for index,values in enumerate(lines)
                if key and (key in values or any(values[i]+values[i+1]==key for i in range(len(values)-1)))]
    locations=[];cursor=0
    for row in rows:
        found=[page for page in candidates(row['label']) if page>=cursor]
        if found:cursor=found[0];locations.append(cursor)
        else:locations.append(None)
    if not locations or locations[0] is None:return [None]*len(rows)
    start=locations[0]
    return [page-start+1 if page is not None else None for page in locations]

def repair(path,pdf):
    from pypdf import PdfReader
    path=Path(path)
    with zipfile.ZipFile(path) as archive:parts={i.filename:(i,archive.read(i.filename)) for i in archive.infolist()}
    parser=E.XMLParser(resolve_entities=False,no_network=True)
    root=E.fromstring(parts['word/document.xml'][1],parser);rows=entries(root)
    if not rows:return {'status':'not_available','reason':'no_native_pageref_cache','entries':0,'verified':0,'changes':[]}
    pages=[page.extract_text() or '' for page in PdfReader(pdf).pages]
    mapped=match_pages(rows,pages);changes=[];unresolved=[]
    for row,page in zip(rows,mapped):
        if page is None:
            unresolved.append({'label':row['label'],'bookmark':row['bookmark']});continue
        cached=''.join(node.text or '' for node in row['nodes'])
        if cached!=str(page):
            changes.append({'label':row['label'],'bookmark':row['bookmark'],'old':cached,'page':page})
            row['nodes'][0].text=str(page)
            for node in row['nodes'][1:]:node.text=''
    if changes:
        parts['word/document.xml']=(parts['word/document.xml'][0],E.tostring(root,encoding='UTF-8',xml_declaration=True,standalone=True))
        temporary=path.with_suffix('.toc-pending.docx')
        try:
            with zipfile.ZipFile(temporary,'w',zipfile.ZIP_DEFLATED) as output:
                for info,value in parts.values():output.writestr(info,value)
            os.replace(temporary,path)
        finally:temporary.unlink(missing_ok=True)
    return {'status':'verified' if not unresolved else 'incomplete','entries':len(rows),
            'verified':len(rows)-len(unresolved),'changes':changes,'unresolved':unresolved,
            'method':'exact_heading_lines_in_actual_rendered_pdf','native_fields_retained':True,
            'pdf_pages':len(pages),'visual_acceptance':'pending'}
