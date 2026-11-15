"""Real subprocess pipes exercise backpressure, errors and shutdown."""
import subprocess
import os
import sys
import time

import pytest

from app.worker_io import FrameTooLarge, WorkerIO


def child(code, **kwargs):
    return subprocess.Popen([sys.executable, '-I', '-X', 'utf8', '-c', code],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), start_new_session=os.name != 'nt', **kwargs)


def assert_closed(channel):
    assert channel.process.poll() is not None
    assert not channel.reader.is_alive()
    assert not channel.writer.is_alive()
    assert channel.process.stdin.closed and channel.process.stdout.closed


def test_shutdown_releases_reader_with_full_queue():
    channel = WorkerIO(child('import sys,time;sys.stdout.write("line\\n"*100);sys.stdout.flush();time.sleep(30)'))
    try:
        deadline = time.monotonic() + 3
        while not channel.incoming.full() and time.monotonic() < deadline:
            time.sleep(.01)
        assert channel.incoming.full()
    finally:
        channel.close()
    assert_closed(channel)


def test_blocked_stdin_write_still_checks_cancellation():
    channel = WorkerIO(child('import time;print("ready",flush=True);time.sleep(30)'))
    try:
        assert channel.receive(3).rstrip(b'\r\n') == b'ready'
        deadline = time.monotonic() + .2
        def check():
            if time.monotonic() >= deadline:
                raise InterruptedError('synthetic cancellation')
        with pytest.raises(InterruptedError, match='cancellation'):
            channel.send(b'x' * (2 * 1024 * 1024), check)
    finally:
        channel.close()
    assert_closed(channel)


def test_decode_error_reaches_consumer_instead_of_waiting_for_timeout():
    channel = WorkerIO(child('import sys;sys.stdout.buffer.write(b"\\xff\\n");sys.stdout.flush()',
                            text=True, encoding='utf-8'))
    try:
        with pytest.raises(UnicodeDecodeError):
            channel.receive(3)
    finally:
        channel.close()
    assert_closed(channel)


def test_oversized_frame_reaches_consumer_and_stops_reader():
    channel = WorkerIO(child('print("x"*100,flush=True)'), max_frame_bytes=32)
    try:
        with pytest.raises(FrameTooLarge):
            channel.receive(3)
    finally:
        channel.close()
    assert_closed(channel)


def test_roundtrip_and_eof_preserve_message_order():
    with WorkerIO(child('import sys;sys.stdout.buffer.write(sys.stdin.buffer.readline());sys.stdout.buffer.flush()')) as channel:
        channel.send(b'fixture\n', lambda: None)
        assert channel.receive(3) == b'fixture\n'
        assert channel.receive(3) is None
    assert_closed(channel)


@pytest.mark.skipif(os.name != 'nt', reason='Windows inherited pipe handle regression')
def test_shutdown_releases_pipes_inherited_by_orphan_descendant():
    import _winapi
    code = ('import sys,subprocess;sys.stdin.buffer.readline();'
            'p=subprocess.Popen([sys.executable,"-I","-c","import time;time.sleep(30)"],'
            'stdin=sys.stdin,stdout=sys.stdout,stderr=sys.stderr);print(p.pid,flush=True)')
    channel = WorkerIO(child(code))
    handle = None
    try:
        channel.send(b'spawn\n', lambda: None)
        descendant = int(channel.receive(3))
        handle = _winapi.OpenProcess(0x00100001, False, descendant)
        channel.process.wait(timeout=3)
        channel.close()
        assert_closed(channel)
        assert _winapi.WaitForSingleObject(handle, 1000) == _winapi.WAIT_OBJECT_0
    finally:
        if handle is not None:
            if _winapi.WaitForSingleObject(handle, 0) != _winapi.WAIT_OBJECT_0:
                _winapi.TerminateProcess(handle, 1)
            _winapi.CloseHandle(handle)
        channel.close()
