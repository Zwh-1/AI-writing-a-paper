import hashlib,io,json,sqlite3,zipfile
from pathlib import Path
import pytest
from test_workbench import client,project
from app import db,exports,security


def test_backup_restore_accepts_seekable_stream_and_preserves_database(client):
    pid=project(client)
    original=security.put_blob(b'x'*(3*1024*1024))
    result=exports.backup();archive=exports.DATA/'backups'/result['filename']
    class BoundedStream:
        def __init__(self,stream):self.stream=stream
        def seek(self,*args):return self.stream.seek(*args)
        def tell(self):return self.stream.tell()
        def seekable(self):return True
        def read(self,size=-1):
            assert size<4*1024*1024,'archive transport requested an unbounded read'
            return self.stream.read(size)
    with archive.open('rb') as stream:restored=exports.restore_backup(BoundedStream(stream))
    folder=Path(restored['restored_data_directory'])
    assert (folder/'objects'/original).read_bytes()==b'x'*(3*1024*1024)
    with sqlite3.connect(folder/'workbench.sqlite3') as conn:
        assert conn.execute('SELECT id FROM projects WHERE id=?',(pid,)).fetchone()[0]==pid
    assert db.one('SELECT id FROM projects WHERE id=?',(pid,))


def test_invalid_backup_hash_cleans_only_its_unpublished_staging(client):
    project(client)
    data=io.BytesIO();payload=b'not a database'
    with zipfile.ZipFile(data,'w') as archive:
        archive.writestr('workbench.sqlite3',payload)
        archive.writestr('manifest.json',json.dumps({'files':{'workbench.sqlite3':'0'*64}}))
    parent=exports.DATA/'restored';parent.mkdir(exist_ok=True)
    marker=parent/'unrelated.txt';marker.write_text('retain')
    with pytest.raises(ValueError,match='哈希'):exports.restore_backup(data.getvalue())
    assert list(parent.iterdir())==[marker]


def test_invalid_archive_is_rejected_as_input_without_publishing_a_copy(client):
    project(client)
    with pytest.raises(ValueError,match='备份格式'):exports.restore_backup(b'not a ZIP archive')
    assert list((exports.DATA/'restored').iterdir())==[]


def test_blob_publish_failure_never_exposes_partial_final_content(client,monkeypatch):
    import os
    payload=b'never publish partial bytes';identity=hashlib.sha256(payload).hexdigest()
    original=os.replace
    def fail(source,destination):
        if Path(destination)==security.safe_object(identity):raise OSError('synthetic rename failure')
        return original(source,destination)
    monkeypatch.setattr(os,'replace',fail)
    with pytest.raises(OSError,match='synthetic'):security.put_blob(payload)
    assert not security.safe_object(identity).exists()
    assert not list((security.DATA/'objects').glob('.blob-*.pending'))


def test_blob_publish_reuses_an_identical_winner_after_windows_sharing_failure(client,monkeypatch):
    import os
    payload=b'same response returned by independent reviews'
    identity=hashlib.sha256(payload).hexdigest()
    original=os.replace
    def another_writer_wins(source,destination):
        if Path(destination)==security.safe_object(identity):
            Path(destination).write_bytes(payload)
            raise PermissionError('synthetic Windows sharing violation after concurrent publication')
        return original(source,destination)
    monkeypatch.setattr(os,'replace',another_writer_wins)
    assert security.put_blob(payload)==identity
    assert security.read_blob(identity)==payload
    assert not list((security.DATA/'objects').glob('.blob-*.pending'))
