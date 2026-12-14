"""Read explicit Word comments separately from a thesis manuscript body."""
import io
import zipfile
from xml.etree import ElementTree as ET
from fastapi import HTTPException
from . import security


def comments(original):
    if original['extension']!='.docx':return []
    try:
        with zipfile.ZipFile(io.BytesIO(security.safe_object(original['sha256']).read_bytes())) as archive:
            if 'word/comments.xml' not in archive.namelist():return []
            if archive.getinfo('word/comments.xml').file_size>3_000_000:raise HTTPException(422,'Word批注内容较多，请分批导入')
            root=ET.fromstring(archive.read('word/comments.xml'))
            w='{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
            rows=[]
            for node in root.findall(w+'comment'):
                text=' '.join(''.join(p.itertext()).strip() for p in node.findall(w+'p')).strip()
                if text:rows.append({'id':node.get(w+'id',''),'text':text})
            return rows
    except (zipfile.BadZipFile,ET.ParseError) as error:
        raise HTTPException(422,'Word批注无法解析，请核对原件或粘贴反馈内容') from error
