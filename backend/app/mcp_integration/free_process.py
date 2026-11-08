"""Bound subprocess output before materializing it in application memory."""
import subprocess
import tempfile
import time
from .contracts import fail


def read_command(command, *, maximum=5 * 1024 * 1024, timeout=20):
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(command, stdout=output, stderr=subprocess.DEVNULL,
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        deadline = time.monotonic() + timeout
        try:
            while process.poll() is None:
                if output.tell() > maximum: fail('RESULT_TOO_LARGE', '子进程输出超过本次读取限额', 409)
                if time.monotonic() > deadline: fail('PROCESS_TIMEOUT', '子进程读取超时', 409)
                time.sleep(.02)
            output.seek(0); raw = output.read(maximum + 1)
            if len(raw) > maximum: fail('RESULT_TOO_LARGE', '子进程输出超过本次读取限额', 409)
            if process.returncode: fail('PROCESS_READ_FAILED', '无法读取所选对象', 409)
            return raw
        finally:
            if process.poll() is None: process.kill()
            process.wait(timeout=5)
