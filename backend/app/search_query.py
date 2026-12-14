"""Shared validation and literal navigation excerpts for local material search."""
import re
from fastapi import HTTPException
from . import db

KINDS={'research','rules','guidance','example','all'}
QUERY_STOP={'的','了','是','在','与','和','及','或','请','是否','如何','什么','哪些','怎么','为什么','一个','一种','我们','本文','本章','本节'}


def validate(query, limit, *, maximum=100):
    if not isinstance(query,str) or not query.strip() or len(query)>5000:
        raise HTTPException(422,'检索问题须为1至5000字')
    if type(limit) is not int or not 1<=limit<=maximum:
        raise HTTPException(422,f'检索数量须为1至{maximum}')
    return query.strip()


def file_scope(pid, file_ids):
    # None means the project; [] is an explicitly empty selection.
    if file_ids is None:return None
    if not isinstance(file_ids,list) or len(file_ids)>1000 or any(not isinstance(fid,str) or not fid for fid in file_ids):
        raise HTTPException(422,'原件范围须为最多1000个资料ID')
    ids=list(dict.fromkeys(file_ids))
    if ids:
        found=db.rows('SELECT id FROM files WHERE project_id=? AND id IN (SELECT value FROM json_each(?))',(pid,db.dumps(ids)))
        if {row['id'] for row in found}!=set(ids):
            raise HTTPException(404,'原件范围包含其他项目或不存在的资料')
    return ids


def lexical_terms(query):
    from .parsers import tokens
    return list(dict.fromkeys(word for word in tokens(query).split() if word not in QUERY_STOP and re.search(r'[^\W_]',word,re.UNICODE)))


def expanded_terms(pid, query):
    expanded=[query]
    for row in db.rows('SELECT zh,en FROM terms WHERE project_id=?',(pid,)):
        aliases=[value.strip() for value in (row['zh'],row['en']) if isinstance(value,str) and value.strip()]
        if any(alias.casefold() in query.casefold() for alias in aliases):expanded.extend(aliases)
    words=lexical_terms(' '.join(expanded))
    return words if len(words)<=256 else words[:128]+words[-128:]


def excerpt(text, query, length=240):
    # Sweep valid start positions for each concept. Merge its intervals first,
    # so repeated words never outweigh a window covering distinct concepts.
    if len(text)<=length:return text
    from collections import defaultdict
    words=lexical_terms(query)
    if len(words)>256:words=words[:128]+words[-128:]
    events=defaultdict(int)
    for word in words:
        intervals=[]
        for index,match in enumerate(re.finditer(re.escape(word),text,re.IGNORECASE)):
            if index>=256:break
            a=max(0,match.end()-length);b=min(match.start(),len(text)-length)
            if a>b:continue
            if intervals and a<=intervals[-1][1]+1:intervals[-1][1]=max(intervals[-1][1],b)
            else:intervals.append([a,b])
        for a,b in intervals:events[a]+=1;events[b+1]-=1
    coverage=best=0;start=0
    for position,change in sorted(events.items()):
        coverage+=change
        if coverage>best:best=coverage;start=position
    return ('…' if start else '')+text[start:start+length]+('…' if start+length<len(text) else '')
