"""Bounded Boolean queries: quoted literals, groups, AND/OR/NOT precedence."""
import re
from fastapi import HTTPException
TOKEN=re.compile(r'"(?:\\.|[^"\\])*"|\bAND\b|\bOR\b|\bNOT\b|[()]|[^\s()]+')
def lex(text):return TOKEN.findall(text)
def parse(text):
    tokens=lex(text)
    if not any(t in {'AND','OR','NOT','(',')'} for t in tokens):return None
    if len(tokens)>128:raise HTTPException(422,'检索表达式过长')
    at=0
    def unary(depth=0):
        nonlocal at
        if depth>16 or at>=len(tokens):raise HTTPException(422,'布尔检索缺少操作数或分组过深')
        token=tokens[at];at+=1
        if token=='NOT':return {'op':'not','child':unary(depth+1)}
        if token=='(':
            node=union(depth+1)
            if at>=len(tokens) or tokens[at]!=')':raise HTTPException(422,'检索括号不匹配')
            at+=1;return node
        if token in {'AND','OR',')'}:raise HTTPException(422,'布尔检索操作数无效')
        return {'op':'term','value':token[1:-1].replace(r'\"','"') if token.startswith('"') and token.endswith('"') else token}
    def intersection(depth=0):
        nonlocal at
        node=unary(depth)
        while at<len(tokens) and tokens[at] not in {'OR',')'}:
            if tokens[at]=='AND':at+=1
            node={'op':'and','left':node,'right':unary(depth)}
        return node
    def union(depth=0):
        nonlocal at
        node=intersection(depth)
        while at<len(tokens) and tokens[at]=='OR':at+=1;node={'op':'or','left':node,'right':intersection(depth)}
        return node
    node=union()
    if at!=len(tokens):raise HTTPException(422,'检索表达式包含多余括号')
    def bounded(n,negative=False):
        if n['op']=='term':return not negative
        if n['op']=='not':return bounded(n['child'],not negative)
        effective_or=(n['op']=='or')!=negative
        return (bounded(n['left'],negative) and bounded(n['right'],negative)) if effective_or else (bounded(n['left'],negative) or bounded(n['right'],negative))
    if not bounded(node):raise HTTPException(422,'每个OR分支需有正向检索词，不能枚举无界的否定结果')
    return node

def positive_terms(node,negative=False):
    if node['op']=='term':return [] if negative else [node['value']]
    if node['op']=='not':return positive_terms(node['child'],not negative)
    return positive_terms(node['left'],negative)+positive_terms(node['right'],negative)

def matches(node,text):
    if node['op']=='term':return re.sub(r'\s+',' ',node['value']).casefold() in re.sub(r'\s+',' ',text).casefold()
    if node['op']=='not':return not matches(node['child'],text)
    if node['op']=='and':return matches(node['left'],text) and matches(node['right'],text)
    return matches(node['left'],text) or matches(node['right'],text)


def sql_predicate(node, column='s.text'):
    """Compile literal Boolean filters into bound SQL before candidate LIMIT."""
    if column not in ('s.text', 's.normalized'):raise ValueError('Invalid search column')
    if node['op']=='term':
        return f"_literal_contains({column},?)=1", [node['value']]
    if node['op']=='not':
        sql,args=sql_predicate(node['child'],column)
        return 'NOT ('+sql+')',args
    left,a=sql_predicate(node['left'],column);right,b=sql_predicate(node['right'],column)
    return '('+left+') '+('AND' if node['op']=='and' else 'OR')+' ('+right+')',a+b
