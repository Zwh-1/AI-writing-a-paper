"""Versioned extractive representations; exact originals always remain expandable."""
import re
from . import db,security,documents,memory_store

VERSION='context.extractive.v2'


def store(pid,kind,identity,version,representation,value,refs,state='current'):
    stamp=memory_store.digest(value)
    blob=security.put_blob(db.dumps(value).encode())
    with db.transaction():
        existing=db.one('SELECT * FROM context_artifacts WHERE project_id=? AND source_kind=? AND source_id=? AND source_version=? AND representation=? AND generator_version=? AND input_hash=?',
                        (pid,kind,identity,version,representation,VERSION,stamp))
        if existing:return existing
        key=db.uid()
        db.execute('INSERT INTO context_artifacts VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                   (key,pid,kind,identity,version,representation,VERSION,stamp,blob,db.dumps(refs),state,db.now()))
        return db.one('SELECT * FROM context_artifacts WHERE id=?',(key,))


def chapter(section,revision,*,budget=900,query=''):
    pid=section.get('project_id') or security.require_section(section['id'])['project_id'];version=revision['id']
    existing=db.one("SELECT * FROM context_artifacts WHERE project_id=? AND source_kind='revision' AND source_id=? AND source_version=? AND representation='chapter_blocks' AND generator_version=? AND state='current'",(pid,version,version,VERSION))
    if existing:atlas=db.loads(security.read_blob(existing['artifact_blob']).decode())
    else:
        blocks=[]
        for index,node in enumerate(db.loads(revision['document'],{}).get('content',[])):
            text=documents.plain(node).strip()
            if node.get('type') not in ('paragraph','heading') or not text:continue
            roles=[role for role,pattern in [('method',r'采用|方法|算法|步骤|实验设计'),('claim',r'说明|表明|提出|认为'),('constraint',r'仅当|若|条件|未能|不得|不能|不应|仅限|必须|局限|范围'),('result',r'结论|结果|发现'),('definition',r'定义|术语|称为'),('open_question',r'待补|待验证|尚未|未完成')] if re.search(pattern,text)]
            blocks.append({'paragraph_index':index,'node_id':node.get('attrs',{}).get('nodeId'),'text':text,
                           'roles':roles,'content_hash':memory_store.digest(node),
                           'citations':[n.get('attrs',{}).get('citationId') for n in documents.nodes(node) if n.get('type')=='citation'],
                           'conditions':re.findall(r'[^。！？；]*(?:仅当|若|限定|条件|不得|未能|尚未|不适用)[^。！？；]*',text),'numbers':re.findall(r'\d+(?:\.\d+)?(?:%|％)?',text)})
        atlas={'schema':VERSION,'section_id':section['id'],'revision_id':version,'blocks':blocks,
               'content_hash':memory_store.digest(revision['text']),'evidence':False,'method':'exact_author_blocks'}
        from .resource_refs import make
        existing=store(pid,'revision',version,version,'chapter_blocks',atlas,[make(pid,'revision',version)])
    words=set(re.findall(r'[a-zA-Z0-9_]+|[\u4e00-\u9fff]{2}',query.lower()))
    blocks=atlas['blocks'];ranked=sorted(blocks,key=lambda block:(
        -sum(w in block['text'].lower() for w in words),not bool(block['roles']),not bool(block['numbers']),block['paragraph_index']))
    chosen=[];remaining=budget
    for block in ranked:
        if len(block['text'])<=remaining:chosen.append(block);remaining-=len(block['text'])
    chosen.sort(key=lambda block:block['paragraph_index'])
    selected={b['paragraph_index'] for b in chosen}
    return {'section_id':section['id'],'revision_id':version,'title':section['title'],
            'extracts':[{k:b[k] for k in ('paragraph_index','node_id','text','roles','numbers','citations','conditions','content_hash')} for b in chosen],
            'scope':'selected_whole_paragraphs','evidence':False,'complete':len(chosen)==len(blocks),
            'content_hash':atlas['content_hash'],'artifact_id':existing['id'],
            'omitted_paragraph_indexes':[b['paragraph_index'] for b in blocks if b['paragraph_index'] not in selected],
            'expand_tool':'read_section','notice':'有版本的原文选段导航；未选段落没有提供，不能作为全文已读或事实核验依据'}
