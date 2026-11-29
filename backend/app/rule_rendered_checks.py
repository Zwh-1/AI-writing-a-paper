"""Chapter page minima require final PDF boundaries, never a character proxy."""
import re,hashlib
from pathlib import Path
from . import db

def count_pages(texts,sections):
    found={}
    for section in sections:
        name=re.sub(r'^第[一二三四五六七八九十\d]+章\s*|^\d+(?:\.\d+)*[、.\s]*','',section['title']).strip()
        hits=[]
        for index,text in enumerate(texts):
            # Require a numbered chapter line. Plain running headers and dotted TOC rows do not qualify.
            if any(re.fullmatch(r'(?:第[一二三四五六七八九十\d]+章|\d+)\s*'+re.escape(name),line.strip()) for line in text.splitlines()):hits.append(index)
        if len(hits)==1:found[section['id']]=hits[0]
    counts={}
    for index,section in enumerate(sections):
        start=found.get(section['id']);following=sections[index+1:]
        if start is None or not following:continue
        end=found.get(following[0]['id'])
        if end is not None and end>start:counts[section['id']]={'start_pdf_page':start+1,'end_pdf_page':end,'count':end-start}
    return counts

def check(pdf,docx,package,sections,formatting):
    from .rule_semantics import compile_rule,effective
    rows=[]
    for row in db.loads(package['rules'],[]) if package else []:
        sem=compile_rule(row)
        if sem['document_kind']=='graduation_thesis' and 'review' in sem['stages']:
            active=effective(row,sem)
            if active.get('checker')=='rendered_page_min':rows.append(active)
    if not rows:return {'items':[],'strict_blockers':[],'method':'final_pdf_chapter_boundaries'}
    counts={};reason='没有最终同源PDF，页数不能由字数推定'
    if pdf and Path(pdf).is_file() and formatting.get('components',{}).get('heading_1',{}).get('page_break_before'):
        try:
            from pypdf import PdfReader
            texts=[p.extract_text() or '' for p in PdfReader(pdf).pages]
            counts=count_pages(texts,sections);reason='未能唯一定位相邻编号章标题边界，需目标Office分页核对'
        except Exception as error:reason='最终PDF边界读取失败：'+str(error)[:200]
    items=[]
    from .rule_registry import canonical
    for row in rows:
        targets=[s for s in sections if s['id']==row['scope'] or canonical(s['kind'])==canonical(row['scope'])]
        if not targets:targets=[{'id':None}]
        for target in targets:
            actual=counts.get(target['id']);minimum=db.loads(row.get('value'),0)
            result='unknown' if not actual else 'pass' if actual['count']>=minimum else 'fail'
            items.append({'rule_id':row['id'],'section_id':target['id'],'modality':row['modality'],'result':result,'minimum':minimum,'actual':actual,'reason':reason if not actual else '相邻编号章标题唯一且配置为另起页','docx_sha256':hashlib.sha256(Path(docx).read_bytes()).hexdigest(),'method':'final_pdf_chapter_boundaries'})
    return {'items':items,'strict_blockers':[x for x in items if x['modality']=='mandatory' and x['result']!='pass'],'method':'final_pdf_chapter_boundaries'}
