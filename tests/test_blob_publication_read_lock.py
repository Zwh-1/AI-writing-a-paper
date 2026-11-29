from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import hashlib
from app import security


def setup_objects(tmp_path,monkeypatch):
    (tmp_path/'objects').mkdir();monkeypatch.setattr(security,'DATA',tmp_path)


def test_existing_identical_blob_reads_are_inside_publication_lock(tmp_path,monkeypatch):
    setup_objects(tmp_path,monkeypatch);data=b'identical completed review response';sha=security.put_blob(data)
    target=security.safe_object(sha);original=Path.read_bytes
    lock=security._BLOB_LOCKS[int(sha[:2],16)%len(security._BLOB_LOCKS)]
    def guarded_read(path):
        if path==target and not lock.locked():
            raise PermissionError('simulated Windows sharing conflict before publication lock')
        return original(path)
    monkeypatch.setattr(Path,'read_bytes',guarded_read)
    with ThreadPoolExecutor(max_workers=8) as pool:
        result=list(pool.map(security.put_blob,[data]*24))
    assert result==[sha]*24 and original(target)==data


def test_first_identical_publication_is_complete_for_every_writer(tmp_path,monkeypatch):
    setup_objects(tmp_path,monkeypatch);data=b'review response '*2000;sha=hashlib.sha256(data).hexdigest()
    def publish(_):
        saved=security.put_blob(data)
        return saved,security.read_blob(saved)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results=list(pool.map(publish,range(24)))
    assert results==[(sha,data)]*24
    assert list((tmp_path/'objects').iterdir())==[security.safe_object(sha)]


def test_corrupt_existing_object_is_quarantined_before_replacement(tmp_path,monkeypatch):
    setup_objects(tmp_path,monkeypatch);data=b'complete expected output';sha=hashlib.sha256(data).hexdigest()
    security.safe_object(sha).write_bytes(b'partial corrupt response')
    assert security.put_blob(data)==sha and security.read_blob(sha)==data
    files=list((tmp_path/'tmp'/'corrupt-objects').iterdir())
    assert len(files)==1 and files[0].read_bytes()==b'partial corrupt response'
