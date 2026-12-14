"""OOXML evidence outside the main body, retaining part and note identities."""
import io,zipfile
from xml.etree import ElementTree as ET
W='{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'

def extra_blocks(data):
    from .docx_structure import inline_text
    result=[]
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for name in archive.namelist():
            kind='footnote' if name=='word/footnotes.xml' else 'endnote' if name=='word/endnotes.xml' else 'commentary' if name=='word/comments.xml' else 'header' if name.startswith('word/header') and name.endswith('.xml') else 'footer' if name.startswith('word/footer') and name.endswith('.xml') else None
            if not kind:continue
            root=ET.fromstring(archive.read(name));nodes=list(root) if kind in ('footnote','endnote','commentary') else [root]
            for node in nodes:
                identity=node.get(W+'id','')
                if kind in ('footnote','endnote') and (node.get(W+'type') in ('separator','continuationSeparator','continuationNotice') or identity.startswith('-')):continue
                paragraphs=[inline_text(p) for p in node.iter(W+'p')]
                text='\n'.join(p for p in paragraphs if p.strip())
                if text:result.append({'text':text,'kind':kind,'part':name,'note_id':identity,'section_role':'annotation' if kind=='commentary' else kind})
        if 'word/document.xml' in archive.namelist():
            root=ET.fromstring(archive.read('word/document.xml'))
            for i,node in enumerate(root.iter(W+'txbxContent'),1):
                text='\n'.join(inline_text(p) for p in node.iter(W+'p'))
                if text.strip():result.append({'text':text,'kind':'textbox','part':'word/document.xml','note_id':str(i),'section_role':'textbox'})
    return result
