"""Start process trees before their first instructions and measure user plus system CPU."""

import os
import signal
import subprocess
import sys
from pathlib import Path


if sys.platform == "win32":
    import _winapi
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)

    def _entry(name, result, *arguments):
        function = getattr(_kernel, name)
        function.argtypes = arguments
        function.restype = result
        return function

    class _Accounting(ctypes.Structure):
        _fields_ = [
            ("total_user", ctypes.c_longlong), ("total_kernel", ctypes.c_longlong),
            ("period_user", ctypes.c_longlong), ("period_kernel", ctypes.c_longlong),
            ("page_faults", wintypes.DWORD), ("total_processes", wintypes.DWORD),
            ("active_processes", wintypes.DWORD), ("terminated_processes", wintypes.DWORD),
        ]

    _create_job = _entry("CreateJobObjectW", wintypes.HANDLE, ctypes.c_void_p, wintypes.LPCWSTR)
    _assign = _entry("AssignProcessToJobObject", wintypes.BOOL, wintypes.HANDLE, wintypes.HANDLE)
    _query = _entry("QueryInformationJobObject", wintypes.BOOL, wintypes.HANDLE, ctypes.c_int,
                    ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p)
    _terminate = _entry("TerminateJobObject", wintypes.BOOL, wintypes.HANDLE, wintypes.UINT)
    _resume = _entry("ResumeThread", wintypes.DWORD, wintypes.HANDLE)
    _close = _entry("CloseHandle", wintypes.BOOL, wintypes.HANDLE)

    def _require(result):
        if not result:
            raise ctypes.WinError(ctypes.get_last_error())
        return result

    def _start_suspended(argv, cwd, env, streams):
        current = _winapi.GetCurrentProcess()
        handles = []
        try:
            for stream in streams:
                handles.append(_winapi.DuplicateHandle(
                    current, msvcrt.get_osfhandle(stream.fileno()), current,
                    0, True, _winapi.DUPLICATE_SAME_ACCESS,
                ))
            info = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESTDHANDLES,
                                          lpAttributeList={"handle_list": handles})
            info.hStdInput, info.hStdOutput, info.hStdError = handles
            create_suspended = 0x00000004
            flags = subprocess.CREATE_NO_WINDOW | create_suspended
            return _winapi.CreateProcess(
                None, subprocess.list2cmdline(argv), None, None, True, flags, env,
                os.fsdecode(cwd) if cwd is not None else None, info,
            )[:2]
        finally:
            for handle in handles:
                _winapi.CloseHandle(handle)

    class ProcessTree:
        def __init__(self, argv, cwd, env, stdin, stdout, stderr):
            self.job = _require(_create_job(None, None))
            self.process = None
            self.returncode = None
            self.assigned = False
            try:
                self.process, thread = _start_suspended(argv, cwd, env, (stdin, stdout, stderr))
                try:
                    _require(_assign(self.job, self.process))
                    self.assigned = True
                    if _resume(thread) == 0xFFFFFFFF:
                        raise ctypes.WinError(ctypes.get_last_error())
                finally:
                    _close(thread)
            except BaseException:
                self.close()
                raise

        def sample(self):
            accounting = _Accounting()
            basic_accounting_information = 1
            _require(_query(self.job, basic_accounting_information, ctypes.byref(accounting),
                            ctypes.sizeof(accounting), None))
            complete = accounting.active_processes == 0
            if complete:
                _winapi.WaitForSingleObject(self.process, _winapi.INFINITE)
                self.returncode = _winapi.GetExitCodeProcess(self.process)
            return (accounting.total_user + accounting.total_kernel) / 10_000_000, complete

        def stop(self):
            if self.assigned:
                _require(_terminate(self.job, 1))
            elif self.process is not None:
                _winapi.TerminateProcess(self.process, 1)

        def close(self):
            try:
                if self.process is not None and self.returncode is None:
                    self.stop()
                    _winapi.WaitForSingleObject(self.process, _winapi.INFINITE)
            finally:
                if self.process is not None:
                    _close(self.process)
                _close(self.job)

else:
    class ProcessTree:
        """Linux process groups and wait4 account for running and reaped children."""

        def __init__(self, argv, cwd, env, stdin, stdout, stderr):
            if not Path("/proc/self/stat").is_file():
                raise RuntimeError("CPU-limited search requires Windows or Linux with procfs")
            self.process = subprocess.Popen(
                argv, cwd=cwd, env=env, stdin=stdin, stdout=stdout, stderr=stderr,
                start_new_session=True,
            )
            self.returncode = None
            self.reaped_cpu = 0.0
            self.highwater = 0.0
            self.ticks = os.sysconf("SC_CLK_TCK")

        def _running_group(self):
            total_ticks, live = 0, False
            for entry in Path("/proc").iterdir():
                if not entry.name.isnumeric():
                    continue
                try:
                    stat = (entry / "stat").read_text(errors="replace").rsplit(")", 1)[-1].split()
                    if int(stat[2]) != self.process.pid:
                        continue
                    total_ticks += sum(int(value) for value in stat[11:15])
                    live |= stat[0] != "Z"
                except (FileNotFoundError, ProcessLookupError, PermissionError):
                    continue
            return total_ticks / self.ticks, live

        def sample(self):
            if self.returncode is None:
                pid, code, usage = os.wait4(self.process.pid, os.WNOHANG)
                if pid:
                    self.returncode = os.waitstatus_to_exitcode(code)
                    self.process.returncode = self.returncode
                    self.reaped_cpu = usage.ru_utime + usage.ru_stime
            running, live = self._running_group()
            self.highwater = max(self.highwater, self.reaped_cpu + running)
            return self.highwater, self.returncode is not None and not live

        def stop(self):
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

        def close(self):
            if self.returncode is None:
                self.stop()
                self.process.wait()
