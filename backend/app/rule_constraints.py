"""Constraint intersection, not value inequality, defines a conflict."""
from itertools import product
from . import db
from .rule_registry import canonical
LIMIT=512

def parsed(value,default=None):return db.loads(value,default) if isinstance(value,str) else value if value is not None else default

def _merge(a,b):
    result={k:(None if v[0] is None else set(v[0]),set(v[1])) for k,v in a.items()}
    for field,(allowed,excluded) in b.items():
        old,deny=result.get(field,(None,set()))
        current=allowed if old is None else old if allowed is None else old&allowed
        denied=deny|excluded
        if current is not None:
            current=current-denied
            if not current:return None
        result[field]=(current,denied)
    return result

def _dnf(expr):
    if not expr or not set(expr)-{'scope_note','source_conditions','aggregation'}:return [{}]
    if 'any' in expr:
        rows=[r for child in expr['any'] for r in _dnf(child)]
        if len(rows)>LIMIT:raise OverflowError
        return rows
    if 'all' in expr:
        result=[{}]
        for child in expr['all']:
            options=_dnf(child)
            if len(result)*len(options)>LIMIT:raise OverflowError
            result=[v for a,b in product(result,options) if (v:=_merge(a,b)) is not None]
        return result
    field=expr['field'];value=expr['value'];values=set(value if isinstance(value,list) else [value])
    if field=='section_kind':values={canonical(v) for v in values}
    return [{field:(values,set())}] if expr['op'] in {'eq','in'} else [{field:(None,values)}]

def overlap(a,b):
    if not set(parsed(a.get('operations'),[]))&set(parsed(b.get('operations'),[])):return False
    sa,sb=canonical(a.get('scope','global')),canonical(b.get('scope','global'))
    if sa!='global' and sb!='global' and sa!=sb:return False
    ca=parsed(a.get('conditions',a.get('condition_expression')),{});cb=parsed(b.get('conditions',b.get('condition_expression')), {})
    try:
        left=_dnf(ca);right=_dnf(cb)
        return any(_merge(x,y) is not None for x,y in product(left,right))
    except (OverflowError,KeyError,TypeError):return None

def family(r):
    checker=r.get('checker','manual')
    if checker in {'word_min','word_max','word_range'}:return 'word_count'
    if checker in {'keyword_min','keyword_max'}:return 'keyword_count'
    if checker in {'required_terms','forbidden_terms'}:return 'terms'
    if checker=='format_value':return 'format:'+str(parsed(r.get('value'),{}).get('key'))
    return r.get('rule_key') or checker

def incompatible(a,b):
    if family(a)!=family(b) or family(a)=='manual' or overlap(a,b) is not True:return False
    ca,cb=a.get('checker'),b.get('checker');va,vb=parsed(a.get('value')),parsed(b.get('value'))
    if ca in {'word_min','word_max','word_range'} and cb in {'word_min','word_max','word_range'}:
        aa=(a.get('semantics') or {}).get('aggregation') or parsed(a.get('conditions'),{}).get('aggregation','each_section');bb=(b.get('semantics') or {}).get('aggregation') or parsed(b.get('conditions'),{}).get('aggregation','each_section')
        if aa!=bb:return False
        def interval(c,v):return (v['min'],v['max']) if c=='word_range' else (v,float('inf')) if c=='word_min' else (0,v)
        lo,hi=interval(ca,va);other_lo,other_hi=interval(cb,vb)
        return max(lo,other_lo)>min(hi,other_hi)
    if ca in {'keyword_min','keyword_max'}:
        return ca!=cb and (va>vb if ca=='keyword_min' else vb>va)
    if ca=='section_order':
        graph={}
        for order in (va,vb):
            order=[canonical(v) for v in order]
            for left,right in zip(order,order[1:]):graph.setdefault(left,set()).add(right)
        visiting=set();done=set()
        def cycle(node):
            if node in visiting:return True
            if node in done:return False
            visiting.add(node)
            if any(cycle(n) for n in graph.get(node,())):return True
            visiting.remove(node);done.add(node);return False
        return any(cycle(n) for n in graph)
    if ca in {'required_terms','forbidden_terms'}:
        return ca!=cb and bool(set(va)&set(vb))
    if ca=='format_value':return va.get('expected')!=vb.get('expected')
    if ca=='reference_recent':
        ya=set(range(va['anchor_year']-va['years']+1,va['anchor_year']+1));yb=set(range(vb['anchor_year']-vb['years']+1,vb['anchor_year']+1))
        return not ya&yb and va['minimum']+vb['minimum']>1
    # Minimum counts, minimum ratios and lists of required structure coexist.
    if ca in {'reference_min','reference_foreign_ratio','heading_min','figure_min','table_min','rendered_page_min','required_sections','section_order','reference_foreign_min','keyword_min','keyword_max'}:return False
    return va!=vb
