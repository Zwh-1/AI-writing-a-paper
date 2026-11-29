"""Non-executing language adapters with exact definition line boundaries."""
import ast
import posixpath
import re
from pathlib import PurePosixPath


def python_syntax(text,path):
    try:tree=ast.parse(text,filename=path)
    except SyntaxError as error:
        return {'parser':'python.ast.v1','definitions':[],'imports':[],'calls':[],
                'truncated':False,'diagnostics':[{'line':error.lineno,'message':error.msg}]}
    definitions=[];imports=[];calls=[]
    for node in ast.walk(tree):
        if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)):
            definitions.append({'symbol':node.name,'kind':'class' if isinstance(node,ast.ClassDef) else 'function',
                'start':min([node.lineno,*[decorator.lineno for decorator in node.decorator_list]]),'end':node.end_lineno})
        elif isinstance(node,(ast.Import,ast.ImportFrom)):
            if isinstance(node,ast.ImportFrom):
                target='.'*node.level+(node.module or '')
                bindings=[{'local':alias.asname or alias.name,'imported':alias.name} for alias in node.names]
                imports.append({'target':target,'start':node.lineno,'bindings':bindings})
            else:
                imports.extend({'target':alias.name,'start':node.lineno,'bindings':[
                    {'local':alias.asname or alias.name.split('.')[0],'imported':'*'}]} for alias in node.names)
        elif isinstance(node,ast.Call):
            try:target=ast.unparse(node.func)
            except (ValueError,RecursionError):continue
            if len(target)<160:calls.append({'target':target,'start':node.lineno})
    return {'parser':'python.ast.v1','definitions':sorted(definitions,key=lambda item:(item['start'],item['end'])),
            'imports':imports,'calls':calls,'truncated':False,'diagnostics':[]}


def brace_syntax(text,path):
    from .project_structures import code_mask,balanced
    masked=code_mask(text);definitions=[]
    for match in re.finditer(r'\b(contract|interface|library|function|template)\s+([A-Za-z_$][\w$]*)',masked):
        brace=masked.find('{',match.end());semi=masked.find(';',match.end())
        if brace<0 or semi>=0 and semi<brace:end=semi if semi>=0 else match.end()
        else:end=balanced(masked,brace,'{','}')
        if end is None:end=match.end()
        definitions.append({'symbol':match[2],'kind':'function' if match[1]=='function' else 'contract',
            'start':text.count('\n',0,match.start())+1,'end':text.count('\n',0,end)+1})
    imports=[]
    for match in re.finditer(r'\bimport\s+(?:[\s\S]*?\sfrom\s+)?["\']([^"\']+)["\']\s*;',text):
        imports.append({'target':match[1],'start':text.count('\n',0,match.start())+1,'bindings':[]})
    return {'parser':'brace.navigation.v1','definitions':definitions,'imports':imports,'calls':[],
            'truncated':False,'diagnostics':[],'structural_only':True}


def sql_syntax(text,path):
    from .project_structures import sql_tables
    rows=sql_tables(text,path)
    return {'parser':'sql.ddl.navigation.v1','definitions':[{'symbol':row['name'],'kind':'table',
        'start':text.count('\n',0,row['source_start'])+1,'end':text.count('\n',0,row['source_end'])+1} for row in rows],
        'imports':[],'calls':[],'truncated':False,'diagnostics':[], 'structural_only':True}


def resolve_import(path,target,paths):
    """Resolve only a unique frozen-repository path; no filesystem lookup."""
    candidates=[]
    if path.endswith('.py'):
        dots=len(target)-len(target.lstrip('.'))
        name=target[dots:].replace('.','/')
        if dots:
            parent=str(PurePosixPath(path).parent)
            for _ in range(dots-1):parent=posixpath.dirname(parent)
            bases=[posixpath.normpath(posixpath.join(parent,name))]
        else:
            bases=[name,posixpath.join(str(PurePosixPath(path).parent),name)]
        for base in bases:candidates.extend([base+'.py',base+'/__init__.py'])
    elif target.startswith('.'):
        base=posixpath.normpath(str(PurePosixPath(path).parent/target))
        candidates.append(base)
        candidates.extend(base+suffix for suffix in ('.ts','.tsx','.js','.jsx','.mjs','.cjs','.sol','.circom'))
        candidates.extend(base+'/index'+suffix for suffix in ('.ts','.tsx','.js','.jsx','.mjs','.cjs'))
        if base.endswith('.js'):candidates.extend([base[:-3]+'.ts',base[:-3]+'.tsx'])
    matches=list(dict.fromkeys(candidate for candidate in candidates if candidate in paths))
    return matches[0] if len(matches)==1 else None
