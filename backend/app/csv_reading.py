"""Shared CSV decoding and dialect selection for import, analysis and charts."""
import csv,hashlib,io
from pathlib import Path


def decode_text(data):
    if data.startswith((b'\xff\xfe',b'\xfe\xff')):
        encodings=('utf-16',)
    elif b'\x00' in data[:200]:
        encodings=('utf-16-le','utf-16-be','utf-8-sig','gb18030') if data[1:200:2].count(0)>data[:200:2].count(0) else ('utf-16-be','utf-16-le','utf-8-sig','gb18030')
    else:encodings=('utf-8-sig','gb18030')
    for encoding in encodings:
        try:return data.decode(encoding),encoding
        except UnicodeError:pass
    raise ValueError('无法识别文本编码，请使用UTF-8、GB18030或UTF-16')


def decode_csv(data,options=None):
    if options is not None and not isinstance(options,dict):raise ValueError('CSV解析参数须为对象')
    options=options or {}
    source_sha256=hashlib.sha256(data).hexdigest()
    if options.get('source_sha256') not in (None,source_sha256):raise ValueError('CSV解析参数与原文件哈希不符，请重新选择原始数据')
    encoding=options.get('encoding')
    if encoding is None:text,encoding=decode_text(data)
    else:
        if encoding not in ('utf-8','utf-8-sig','gb18030','utf-16','utf-16-le','utf-16-be'):raise ValueError('CSV编码无效')
        try:text=data.decode(encoding)
        except UnicodeError as error:raise ValueError('CSV内容与指定编码不符') from error
    delimiter=options.get('delimiter')
    if delimiter is not None and delimiter not in (',',';','\t','|'):raise ValueError('CSV分隔符无效')
    if delimiter is None:
        try:delimiter=csv.Sniffer().sniff(text[:65536],delimiters=',;\t|').delimiter
        except csv.Error:delimiter=','
    # All consumers use the same quoting and blank-line behavior.
    return text,{'source_sha256':source_sha256,'encoding':encoding,'delimiter':delimiter,'quotechar':'"','doublequote':True,'skipinitialspace':False}


def registered_options(source,override=None):
    """Reuse the dialect of these exact bytes within the owning project."""
    if override is not None:return override
    from . import db
    return db.setting('csv_reading:'+source['project_id'],{}).get(source['sha256'])


def remember_options(source,selected):
    from . import db
    if selected['source_sha256']!=source['sha256']:raise ValueError('CSV解析参数与原文件哈希不符')
    with db.transaction():
        key='csv_reading:'+source['project_id']
        stored=db.setting(key,{})
        stored[source['sha256']]=selected
        db.set_setting(key,stored)


def read_registered_frame(source,options=None):
    from . import security
    frame,selected=read_frame(security.safe_object(source['sha256']),registered_options(source,options))
    if options is None:remember_options(source,selected)
    return frame,selected


def rows(data,options=None):
    text,selected=decode_csv(data,options)
    return list(csv.reader(io.StringIO(text,newline=''),delimiter=selected['delimiter'],quotechar=selected['quotechar'],doublequote=selected['doublequote'],skipinitialspace=selected['skipinitialspace'])),selected


def read_frame(path,options=None):
    import pandas as pd
    text,selected=decode_csv(Path(path).read_bytes(),options)
    try:
        frame=pd.read_csv(io.StringIO(text),sep=selected['delimiter'],quotechar=selected['quotechar'],doublequote=selected['doublequote'],skipinitialspace=selected['skipinitialspace'])
    except (pd.errors.ParserError,pd.errors.EmptyDataError) as error:raise ValueError('CSV表格内容无效：'+str(error)[:200]) from error
    return frame,selected
