"""Versioned editing dialect. Only server-owned nodes may supply provenance."""
import copy
import hashlib
import json
import re
from fastapi import HTTPException
from . import db, documents

SYNTAX='manuscript-md/v1'
ID=r'[A-Za-z0-9_.:-]{1,160}'
MARKER=re.compile(r'^<!-- block:('+ID+r') -->$',re.M)
TOKEN=re.compile(r'\\.|\[cite:[\w.:-]+\]|\[figref:[\w.:-]+\]|\[\^[\w.-]+\]|\[native:[\w.:-]+\]|\$[^$\n]+\$|\*\*[^*\n]+\*\*|\*[^*\n]+\*|~~[^~\n]+~~|`[^`\n]+`|  \n')
MARKS={'bold':'**','italic':'*','strike':'~~','code':'`'}


def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def fail(message,line=1,column=1):
    raise HTTPException(422,{'code':'MARKDOWN_INVALID','message':f'第 {line} 行第 {column} 列，{message}','line':line,'column':column})


def identity(n):
    return n.get('attrs',{}).get('nodeId')


def node(t,children=None,**attrs):
    result={'type':t,'attrs':{'nodeId':db.uid(),**attrs}}
    if children is not None:result['content']=children
    return result


def inline(n):
    t=n['type']; a=n.get('attrs',{})
    if t=='text':
        value=re.sub(r'([\\*$`\[\]~<>])',r'\\\1',n['text'])
        value=value.replace('\n',r'\n')
        for m in n.get('marks',[]):
            mark=MARKS.get(m['type'],'');value=mark+value+mark
        return value
    if t=='citation':return '[cite:'+a['citationId']+']'
    if t=='crossReference':return '[figref:'+a.get('targetSectionId','')+':'+a['targetId']+']'
    if t=='footnote':return '[^'+identity(n)+']'
    if t=='hardBreak':return '  \n'
    if t=='inlineFormula' and not a.get('omml'):return '$'+(a.get('latex') or a.get('expression',''))+'$'
    return '[native:'+identity(n)+']'


def simple_table(n):
    rows=n.get('content',[])
    return bool(rows and rows[0].get('content') and not n['attrs'].get('artifactId') and
        all(len(row['content'])==len(rows[0]['content']) and all(
            cell.get('attrs',{}).get('colspan',1)==1 and cell.get('attrs',{}).get('rowspan',1)==1 and
            len(cell.get('content',[]))==1 and cell['content'][0]['type']=='paragraph' and
            all(x['type']=='text' and not x.get('marks') and '\n' not in x['text'] and '|' not in x['text'] for x in cell['content'][0].get('content',[]))
            for cell in row['content']) for row in rows))


def block(n):
    t=n['type'];a=n.get('attrs',{});children=n.get('content',[])
    if t in ('paragraph','heading'):
        prefix=('#'*a.get('level',2)+' ') if t=='heading' else ''
        return prefix+''.join(map(inline,children))
    if t=='formula' and not a.get('omml'):return '$$\n'+(a.get('latex') or a.get('expression',''))+'\n$$'
    if t=='codeBlock':
        body=documents.plain(n)
        fence='`'*max(3,1+max(map(len,re.findall(r'`+',body)),default=0))
        return fence+(a.get('language') or '')+'\n'+body+'\n'+fence
    if t=='horizontalRule':return '---'
    if t=='table' and simple_table(n):
        rows=['| '+' | '.join(block(c['content'][0]) for c in row['content'])+' |' for row in children]
        rows.insert(1,'| '+' | '.join('---' for _ in children[0]['content'])+' |');return '\n'.join(rows)
    if t=='blockquote' and all(c['type']=='paragraph' for c in children):return '\n'.join('> '+block(c) for c in children)
    if t in ('bulletList','orderedList') and all(len(c.get('content',[]))==1 and c['content'][0]['type']=='paragraph' for c in children):
        return '\n'.join(('- ' if t=='bulletList' else str(i+a.get('start',1))+'. ')+block(c['content'][0]) for i,c in enumerate(children))
    return ':::'+t+'{version="'+(a.get('assetVersionId') or identity(n))+'"}\n:::'


def serialize(doc):
    blocks=['<!-- block:'+identity(n)+' -->\n'+block(n) for n in doc.get('content',[])]
    for n in documents.nodes(doc):
        if n['type']=='footnote':blocks.append('[^'+identity(n)+']: '+n['attrs']['noteText'].replace('\n','\n    '))
    return '\n\n'.join(blocks)


def read_inline(value,old,notes,line):
    result=[];pool={}
    for n in old.get('content',[]):
        if n['type']!='text':pool.setdefault(inline(n),[]).append(n)
        elif len(n.get('marks',[]))>1 or any(m['type'] not in MARKS for m in n.get('marks',[])):
            fail('此段含组合或专用样式，请在富文本中修改',line)
    def text(s,mark=None):
        if not s:return
        item={'type':'text','text':s}
        if mark:item['marks']=[{'type':mark}]
        if result and result[-1]['type']=='text' and result[-1].get('marks')==item.get('marks'):result[-1]['text']+=s
        else:result.append(item)
    def plain(s):
        if re.search(r'<[!/?a-zA-Z]|!\[|\]\(|\[(?:cite:|figref:|native:|\^)|\$|```|:::',s):fail('标记不完整或包含不支持的 HTML、链接或外部资源',line)
        text(s)
    pos=0
    for m in TOKEN.finditer(value):
        plain(value[pos:m.start()]);s=m.group();pos=m.end()
        if s.startswith('\\'):text('\n' if s==r'\n' else s[1:]);continue
        if s[0] in '*~`':
            name,mark=next((k,v) for k,v in MARKS.items() if s.startswith(v));text(s[len(mark):-len(mark)],name);continue
        existing=pool.get(s,[])
        if s.startswith('[^'):
            key=s[2:-1]
            if key not in notes:fail('脚注缺少定义或重复使用',line,m.start()+1)
            child=copy.deepcopy(existing.pop(0)) if existing else node('footnote')
            child['attrs']['noteText']=notes.pop(key)
        elif existing:child=copy.deepcopy(existing.pop(0))
        elif s.startswith('[cite:'):child=node('citation',citationId=s[6:-1])
        elif s.startswith('[figref:') and s.count(':')==2:
            _,sid,target=s[:-1].split(':');child=node('crossReference',targetSectionId=sid,targetId=target)
        elif s.startswith('$'):child=node('inlineFormula',latex=s[1:-1])
        elif s=='  \n':child=node('hardBreak')
        else:fail('原生节点不能伪造或跨段移动',line,m.start()+1)
        result.append(child)
    plain(value[pos:])
    if any(v for k,v in pool.items() if k.startswith('[native:')):fail('请在富文本中修改原生公式',line)
    return result


def parse_block(value,old,notes,line):
    if old and value==block(old):
        result=copy.deepcopy(old)
        for child in documents.nodes(result):
            if child['type']=='footnote':
                key=identity(child)
                if key not in notes:fail('脚注缺少定义',line)
                child['attrs']['noteText']=notes.pop(key)
        return result
    if value.startswith(':::') or (old and block(old).startswith(':::')):fail('受保护的图表或公式须在富文本中修改',line)
    def build(t,content=None,**a):
        if old and old['type']!=t and old['type'] not in ('paragraph','heading'):fail('不能替换结构化块的类型',line)
        out=node(t,content,**a)
        if old:
            attrs=copy.deepcopy(old['attrs']);attrs.pop('level',None);attrs.update(a);out['attrs']=attrs
        return out
    if value.startswith('```'):
        match=re.fullmatch(r'(`{3,})([\w.+#-]{0,40})\n(.*)\n\1',value,re.S)
        if not match:fail('代码围栏未闭合或语言标记无效',line)
        if len(match[3])>200000:fail('代码块过长，请拆分',line)
        return build('codeBlock',[{'type':'text','text':match[3]}] if match[3] else [],language=match[2])
    if value.startswith('$$'):
        if not value.endswith('$$') or not value[2:-2].strip():fail('请输入完整的独立公式',line)
        return build('formula',latex=value[2:-2].strip())
    if value=='---':return build('horizontalRule')
    lines=value.split('\n')
    if value.startswith('|'):
        if len(lines)<2 or not all(s.endswith('|') and s.startswith('|') for s in lines):fail('表格行必须以竖线开始和结束',line)
        cells=[[v.strip() for v in s[1:-1].split('|')] for s in lines]
        if any(len(row)!=len(cells[0]) for row in cells) or not all(re.fullmatch('-{3,}',v) for v in cells[1]):fail('表格列数或表头分隔行不正确',line)
        cells.pop(1); rows=[]
        for i,row in enumerate(cells):
            r=copy.deepcopy(old['content'][i]) if old and i<len(old.get('content',[])) else node('tableRow',[])
            previous=r['content'];r['content']=[]
            for j,v in enumerate(row):
                c=previous[j] if j<len(previous) else node('tableCell' if i else 'tableHeader',[node('paragraph',[])])
                p=c['content'][0];p['content']=read_inline(v,p,notes,line+i);r['content'].append(c)
            rows.append(r)
        return build('table',rows)
    for pat,t in [(r'^- ','bulletList'),(r'^\d+\. ','orderedList'),(r'^> ','blockquote')]:
        if re.match(pat,value):
            items=[]
            for i,s in enumerate(lines):
                if not re.match(pat,s):fail('请用空行分隔列表和段落',line+i)
                prev=old.get('content',[]) if old and old['type']==t else []
                item=copy.deepcopy(prev[i]) if i<len(prev) else (node('paragraph',[]) if t=='blockquote' else node('listItem',[node('paragraph',[])]))
                p=item if t=='blockquote' else item['content'][0];p['content']=read_inline(re.sub(pat,'',s),p,notes,line+i);items.append(item)
            return build(t,items,**({'start':int(value.split('.')[0])} if t=='orderedList' else {}))
    h=re.match(r'^(#{1,6}) ',value)
    if value.startswith('#######'):fail('标题最多六级',line)
    return build('heading' if h else 'paragraph',read_inline(value[h.end():] if h else value,old or {},notes,line),**({'level':len(h[1])} if h else {}))


def split_blocks(source):
    lines=source.split('\n');start=0;fence=None
    for i,text in enumerate(lines):
        if fence:
            if text==fence:fence=None
            continue
        if not text:
            if i>start:yield '\n'.join(lines[start:i]),start+1
            start=i+1
        elif i==start or (i==start+1 and MARKER.fullmatch(lines[start])):
            match=re.match(r'`{3,}',text)
            if match:fence=match.group()
    if fence:fail('代码围栏未闭合',start+1)
    if start<len(lines):yield '\n'.join(lines[start:]),start+1


def parse(source,base):
    if not isinstance(source,str) or len(source.encode())>4000000:fail('正文格式无效或超过 4 MB')
    source=source.replace('\r\n','\n').replace('\r','\n');notes={};chunks=[]
    original={identity(n):n for n in base.get('content',[])};seen=set()
    for raw,line in split_blocks(source):
        if not raw:continue
        foot=re.fullmatch(r'\[\^([\w.-]+)\]: (.*)',raw,re.S)
        if foot:
            if foot[1] in notes:fail('脚注定义重复',line)
            notes[foot[1]]=foot[2].replace('\n    ','\n');continue
        marker=MARKER.match(raw);old=None
        if marker:
            key=marker[1];old=original.get(key)
            if not old or key in seen:fail('段落标识重复或不属于当前版本',line)
            seen.add(key);raw=raw[marker.end()+1:];line+=1
        if '<!--' in raw and not raw.startswith('```'):fail('请保留段落标记并用空行分隔',line)
        chunks.append((raw,old,line))
    for key,n in original.items():
        if key not in seen and block(n).startswith(':::'):fail('缺少受保护的图表或公式，请在富文本中删除')
    result=copy.deepcopy(base);result['content']=[parse_block(v,n,notes,l) for v,n,l in chunks]
    if notes:fail('存在未引用的脚注定义')
    if not result['content']:fail('请保留至少一个段落')
    if any(n['type']=='text' and len(n['text'])>200000 for n in documents.nodes(result)):fail('单段文字过长，请拆分')
    return documents.normalize(result)


def changes(before,after):
    left={identity(n):n for n in before.get('content',[])};right={identity(n):n for n in after.get('content',[])}
    return [{'node_id':k,'before':documents.plain(left[k]) if k in left else '', 'after':documents.plain(right[k]) if k in right else '',
             'evidence_review':any(left.get(k,{}).get('attrs',{}).get(f) for f in ('evidenceIds','sourceIds','knowledgeUnitIds','claimEvidence','factIds','documentReadingIds'))}
            for k in dict.fromkeys([*left,*right]) if left.get(k)!=right.get(k)]
