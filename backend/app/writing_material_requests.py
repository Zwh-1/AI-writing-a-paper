"""Turn recorded material gaps into bounded, traceable local reading work."""
from .writing_quality_protocols import digest

VERSION = 'writing.material.requests.v1'
_INFORMATIONAL = ('向量索引', '全文检索', '已提供该文献的全部解析文本', '已按本次问题读取',
                  '已按问题读取', '已读取旧版文档来源文本', '本次文献阅读仍待核对',
                  '仅供导航', '不代表语义', '方法、条件与局限是否支持')


def collect(candidate, context, bundle=None):
    values = []
    for origin, items in (
        ('retrieval_requests', candidate.get('retrieval_requests', [])),
        ('missing_materials', candidate.get('missing_materials', [])),
        ('evidence_gaps', context.get('evidence_gaps', [])),
        ('research_gaps', context.get('research_gaps', [])),
        ('bundle_gaps', (bundle or {}).get('gaps', []))):
        for item in items if isinstance(items, list) else []:
            row = {'query': item} if isinstance(item, str) else dict(item) if isinstance(item, dict) else {}
            text = str(row.get('query') or row.get('question') or row.get('reason') or row.get('message') or '').strip()
            if not text or row.get('kind') == 'semantic_assessment_required':continue
            if origin not in ('retrieval_requests', 'missing_materials') and any(word in text for word in _INFORMATIONAL):continue
            ref = row.get('source_ref') or {}
            request = {key: row[key] for key in ('file_id', 'reading_id', 'paragraph_index') if key in row}
            if isinstance(ref, dict):
                request['file_id'] = request.get('file_id') or ref.get('file_id') or (ref.get('id') if ref.get('type') == 'file' else None)
                if ref.get('id'):request['source_ref'] = ref
            request.update(query=text[:5000], origin=origin, status='pending', attempts=0)
            request['id'] = digest([request.get('file_id'), request.get('reading_id'), request.get('source_ref'), request['query']])
            if not any(old['id'] == request['id'] for old in values):values.append(request)
    return values


def originals(context):
    result = set()
    for lane, field in (('sources', 'id'), ('knowledge_units', 'unit_id'), ('project_evidence', 'id')):
        for row in context.get(lane, []):
            if row.get('kind') == 'author_statement':continue
            text = row.get('text')
            if isinstance(text, str) and text:result.add((lane, row.get(field) or row.get('id'), digest(text)))
    return result


def provided(request, context, before):
    new = originals(context)-before
    fid=request.get('file_id')
    if not fid:return bool(new)
    return any(row.get('file_id')==fid and (lane,row.get(field) or row.get('id'),digest(row.get('text',''))) in new
        for lane,field in (('sources','id'),('knowledge_units','unit_id'),('project_evidence','id'))
        for row in context.get(lane,[]))


def retrieve(task, section, query, requests, operation, max_chars):
    from . import writing_retrieval, document_preparation
    from . import db
    for request in requests:
        if request.get('reading_id') and not request.get('file_id'):
            reading=db.one('SELECT file_id FROM document_readings WHERE id=? AND project_id=?',
                           (request['reading_id'],task['project_id']))
            if reading:request['file_id']=reading['file_id']
    files = list(dict.fromkeys(row['file_id'] for row in requests if row.get('file_id')))
    library = None
    if files:
        library = document_preparation.prepare(task['project_id'], query, section['id'],
            max_chars=max_chars, findings={'items': [{'file_id':fid, 'name':'待补读原件'} for fid in files]})
    return writing_retrieval.prepare(task['project_id'], section['id'], query,
        operation=operation, max_chars=max_chars, library_context=library)
