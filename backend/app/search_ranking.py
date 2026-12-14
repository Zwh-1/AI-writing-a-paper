"""Deterministic multi-concept ranking; navigation relevance is not support."""
import re
from .search_query import lexical_terms


def details(text,query,title='',channels=(),_terms=None):
    terms=_terms if _terms is not None else lexical_terms(query);body=set(lexical_terms(text));names=set(lexical_terms(title))
    matched=[term for term in terms if term in body]
    title_terms=[term for term in terms if term in names]
    return {'strategy':'concept_coverage_v1','matched_terms':matched,'query_terms':terms,
            'term_coverage':len(matched)/max(1,len(terms)),'title_coverage':len(title_terms)/max(1,len(terms)),
            'channels':list(channels),'semantic_support':'not_checked'}


def title_match(title,query):
    words=lexical_terms(query)
    if not words:return False
    name=re.sub(r'\.[A-Za-z0-9]+$','',title)
    if query.strip().casefold() in name.casefold():return True
    return len(words)>1 and details('',query,name)['title_coverage']>=.8


def rank(items,query,limit,*,diversify=True):
    scored=[];terms=lexical_terms(query)
    if len(terms)>256:terms=terms[:128]+terms[-128:]
    for position,item in enumerate(items):
        existing=item.get('match_details',{});channels=existing.get('channels',['original_text'])
        match=details(item.get('text',''),query,item.get('name',''),channels,_terms=terms)
        # Coverage of independent query concepts matters more than repeated words.
        score=4*match['term_coverage']+.6*match['title_coverage']+1/(1+position)
        scored.append((score,position,{**item,'match_details':match,'semantic_support':'not_checked'}))
    result=[];counts={}
    while scored and len(result)<limit:
        best=max(range(len(scored)),key=lambda index:(scored[index][0]/(1+.35*counts.get(scored[index][2].get('file_id'),0)) if diversify else scored[index][0],-scored[index][1]))
        score,position,item=scored.pop(best);result.append(item)
        identity=item.get('file_id');counts[identity]=counts.get(identity,0)+1
    return result
