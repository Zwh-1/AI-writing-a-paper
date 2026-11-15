"""Bound pipe queues and keep cancellation checks outside blocking OS writes."""
import queue
import subprocess
import threading
from contextlib import suppress
from .worker_process_tree import ProcessTree


class FrameTooLarge(ValueError):
    pass


class WorkerIO:
    def __init__(self, process, *, max_frame_bytes=None):
        self.process = process
        try:
            self.tree = ProcessTree(process)
        except BaseException:
            if process.poll() is None: process.kill()
            process.wait(timeout=3)
            process.stdin.close(); process.stdout.close()
            raise
        self.maximum = max_frame_bytes
        self.incoming = queue.Queue(maxsize=2)
        self.outgoing = queue.Queue(maxsize=1)
        self.stopped = threading.Event()
        self.reader = threading.Thread(target=self._read, name='worker-pipe-reader', daemon=True)
        self.writer = threading.Thread(target=self._write, name='worker-pipe-writer', daemon=True)
        self.reader.start()
        self.writer.start()

    def _offer(self, value):
        # A consumer can leave with a full queue after cancellation or a callback
        # failure. Never leave the reader permanently blocked in Queue.put().
        while not self.stopped.is_set():
            try:
                self.incoming.put(value, timeout=.1)
                return
            except queue.Full:
                pass

    def _read(self):
        try:
            while not self.stopped.is_set():
                line = self.process.stdout.readline(self.maximum + 1 if self.maximum is not None else -1)
                if not line:
                    self._offer(None)
                    return
                if self.maximum is not None and (len(line) > self.maximum or not line.endswith(b'\n')):
                    raise FrameTooLarge('Worker RPC frame exceeds its byte limit')
                self._offer(line)
        except Exception as error:
            self._offer(error)

    def _write(self):
        while not self.stopped.is_set():
            try:
                data, done, errors = self.outgoing.get(timeout=.1)
            except queue.Empty:
                continue
            try:
                self.process.stdin.write(data)
                self.process.stdin.flush()
            except Exception as error:
                errors.append(error)
            finally:
                done.set()

    def send(self, data, check):
        check()
        done = threading.Event(); errors = []
        self.outgoing.put_nowait((data, done, errors))
        while not done.wait(.1):
            check()
        if errors:
            raise errors[0]

    def receive(self, timeout):
        value = self.incoming.get(timeout=timeout)
        if isinstance(value, Exception):
            raise value
        return value

    def close(self):
        self.stopped.set()
        # Kill/wait before closing buffered streams: closing a stream while its
        # thread holds the I/O lock can itself hang the caller.
        try:
            self.tree.terminate()
            if self.process.poll() is None:
                self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)
        finally:
            self.tree.close()
            self.reader.join(timeout=1)
            self.writer.join(timeout=1)
            if not self.writer.is_alive():
                with suppress(BrokenPipeError, OSError):self.process.stdin.close()
            if not self.reader.is_alive():
                self.process.stdout.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
