"""Bind a trusted, stdin-blocked local CLI to a kill-on-close Windows job."""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w


class _Basic(c.Structure):
    _fields_ = [("process_time", c.c_int64), ("job_time", c.c_int64), ("flags", w.DWORD),
                ("min_ws", c.c_size_t), ("max_ws", c.c_size_t), ("active", w.DWORD),
                ("affinity", c.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD)]


class _Extended(c.Structure):
    _fields_ = [("basic", _Basic), ("io", c.c_uint64 * 6), ("limits", c.c_size_t * 4)]


class WindowsJob:
    def __init__(self):
        dll = self.dll = c.WinDLL("kernel32", use_last_error=True)
        for name, args, result in (
            ("CreateJobObjectW", (c.c_void_p, w.LPCWSTR), w.HANDLE),
            ("SetInformationJobObject", (w.HANDLE, c.c_int, c.c_void_p, w.DWORD), w.BOOL),
            ("OpenProcess", (w.DWORD, w.BOOL, w.DWORD), w.HANDLE),
            ("AssignProcessToJobObject", (w.HANDLE, w.HANDLE), w.BOOL),
            ("CloseHandle", (w.HANDLE,), w.BOOL),
        ):
            function = getattr(dll, name)
            function.argtypes, function.restype = args, result
        self.handle = dll.CreateJobObjectW(None, None)
        if not self.handle:
            raise c.WinError(c.get_last_error())
        limit = _Extended()
        limit.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not dll.SetInformationJobObject(self.handle, 9, c.byref(limit), c.sizeof(limit)):
            err = c.get_last_error()
            self.close()
            raise c.WinError(err)

    def assign(self, pid: int) -> None:
        process = self.dll.OpenProcess(0x101, False, pid)  # PROCESS_TERMINATE | PROCESS_SET_QUOTA
        if not process:
            raise c.WinError(c.get_last_error())
        try:
            if not self.dll.AssignProcessToJobObject(self.handle, process):
                raise c.WinError(c.get_last_error())
        finally:
            self.dll.CloseHandle(process)

    def close(self) -> None:
        if self.handle:
            self.dll.CloseHandle(self.handle)
            self.handle = None
