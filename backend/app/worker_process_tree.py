"""Own worker descendants so inherited pipe handles cannot outlive cleanup."""
import os
import signal
from contextlib import suppress


if os.name == 'nt':
    import ctypes
    from ctypes import wintypes

    class _BasicLimits(ctypes.Structure):
        _fields_ = [('process_time', ctypes.c_int64), ('job_time', ctypes.c_int64),
                    ('flags', wintypes.DWORD), ('minimum_working_set', ctypes.c_size_t),
                    ('maximum_working_set', ctypes.c_size_t), ('active_processes', wintypes.DWORD),
                    ('affinity', ctypes.c_size_t), ('priority', wintypes.DWORD), ('scheduling', wintypes.DWORD)]

    class _IOCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint64) for name in ('reads', 'writes', 'other', 'read_bytes', 'write_bytes', 'other_bytes')]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [('basic', _BasicLimits), ('io', _IOCounters), ('process_memory', ctypes.c_size_t),
                    ('job_memory', ctypes.c_size_t), ('peak_process_memory', ctypes.c_size_t),
                    ('peak_job_memory', ctypes.c_size_t)]

    _kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    _kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _kernel.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _kernel.SetInformationJobObject.restype = wintypes.BOOL
    _kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _kernel.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel.TerminateJobObject.restype = wintypes.BOOL
    _kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel.CloseHandle.restype = wintypes.BOOL


class ProcessTree:
    def __init__(self, process):
        self.job = None
        self.group = None
        if os.name == 'nt':
            job = _kernel.CreateJobObjectW(None, None)
            if not job:
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                limits = _ExtendedLimits()
                limits.basic.flags = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                if not _kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                    raise ctypes.WinError(ctypes.get_last_error())
                if not _kernel.AssignProcessToJobObject(job, int(process._handle)):
                    if process.poll() is None:
                        raise ctypes.WinError(ctypes.get_last_error())
                    return
                self.job = job
                job = None
            finally:
                if job is not None:
                    _kernel.CloseHandle(job)
        else:
            # Only signal a private worker group, never the application's group.
            with suppress(ProcessLookupError):
                if os.getpgid(process.pid) == process.pid:
                    self.group = process.pid

    def terminate(self):
        if self.job is not None:
            if not _kernel.TerminateJobObject(self.job, 1):
                raise ctypes.WinError(ctypes.get_last_error())
        elif self.group is not None:
            with suppress(ProcessLookupError):
                os.killpg(self.group, signal.SIGTERM)

    def close(self):
        if self.job is not None:
            job, self.job = self.job, None
            _kernel.CloseHandle(job)  # Kills survivors even when the leader exited.
        elif self.group is not None:
            group, self.group = self.group, None
            with suppress(ProcessLookupError):
                os.killpg(group, signal.SIGKILL)
