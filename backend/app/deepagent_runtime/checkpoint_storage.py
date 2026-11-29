"""Lossless content-addressed checkpoint chunks with a verified reference closure."""
import hashlib,json,re,zlib
from .. import db,security
from .contracts import ResearchStop

SCHEMA='checkpoint.chunks.v1'
CHUNK=64*1024


def save(raw,allowed_refs=()):
    chunks=[]
    for at in range(0,len(raw),CHUNK):chunks.append(security.put_blob(b'CPC1'+zlib.compress(raw[at:at+CHUNK],3)))
    refs={value.decode() for value in re.findall(rb'(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])',raw)}
    allowed=set(allowed_refs)
    refs=sorted(ref for ref in refs if ref in allowed and security.safe_object(ref).is_file())
    packet={'schema':SCHEMA,'raw_bytes':len(raw),'raw_sha256':hashlib.sha256(raw).hexdigest(),
            'chunk_size':CHUNK,'chunks':chunks,'references':refs}
    return security.put_blob(db.dumps(packet).encode()),packet


def manifest(blob):
    raw=security.read_blob(blob)
    if raw.startswith(b'{'):
        value=json.loads(raw)
        if value.get('schema')!=SCHEMA:raise ResearchStop('failed','检查点存储协议无效')
        return value
    return None


def load(blob,maximum):
    from .checkpoints import decode_image
    data=security.read_blob(blob)
    if not data.startswith(b'{'):return decode_image(data,maximum)
    packet=manifest(blob)
    if type(packet.get('raw_bytes')) is not int or not 0<packet['raw_bytes']<=maximum:raise ResearchStop('limited','检查点原始容量超出限制')
    if not isinstance(packet.get('chunks'),list) or len(packet['chunks'])>(maximum+CHUNK-1)//CHUNK:raise ResearchStop('failed','检查点分块目录无效')
    parts=[];size=0
    for sha in packet['chunks']:
        value=security.read_blob(sha)
        if not value.startswith(b'CPC1'):raise ResearchStop('failed','检查点分块编码无效')
        stream=zlib.decompressobj();part=stream.decompress(value[4:],CHUNK+1)
        if len(part)>CHUNK or not stream.eof or stream.unused_data or stream.unconsumed_tail:raise ResearchStop('failed','检查点分块损坏')
        size+=len(part)
        if size>packet['raw_bytes']:raise ResearchStop('failed','检查点分块容量无效')
        parts.append(part)
    raw=b''.join(parts)
    if len(raw)!=packet['raw_bytes'] or hashlib.sha256(raw).hexdigest()!=packet['raw_sha256']:raise ResearchStop('failed','检查点原始哈希不匹配')
    return raw
