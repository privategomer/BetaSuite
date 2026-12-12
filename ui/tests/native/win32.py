"""Native lifetime and window operations for the isolated Windows case."""

import ctypes as api
from ctypes.wintypes import DWORD, HANDLE, HWND, LPARAM, UINT, WPARAM


class ExtendedJobLimits(api.Structure):
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION embeds the basic limits first.
    _fields_ = [
        ('process_time', api.c_int64), ('job_time', api.c_int64), ('flags', DWORD),
        ('min_working_set', api.c_size_t), ('max_working_set', api.c_size_t),
        ('process_limit', DWORD), ('affinity', api.c_size_t), ('priority', DWORD),
        ('scheduling', DWORD), ('io_counters', api.c_uint64 * 6),
        ('memory_limits_and_peaks', api.c_size_t * 4),
    ]


def contain_driver():
    # Only the driver holds this non-inheritable job handle. Windows closes
    # it at driver exit, even on timeout, taking surviving descendants with
    # it. Engine exit assertions run while the handle is still open.
    kernel = api.WinDLL('kernel32', use_last_error=True)
    kernel.CreateJobObjectW.restype = HANDLE
    kernel.GetCurrentProcess.restype = HANDLE
    job = HANDLE(kernel.CreateJobObjectW(None, None))
    if not job:
        raise api.WinError(api.get_last_error())
    limits = ExtendedJobLimits(flags=0x2000)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    extended_limit_information = 9
    if not kernel.SetInformationJobObject(job, extended_limit_information, api.byref(limits), api.sizeof(limits)):
        raise api.WinError(api.get_last_error())
    if not kernel.AssignProcessToJobObject(job, HANDLE(kernel.GetCurrentProcess())):
        raise api.WinError(api.get_last_error())


def close_window(pid, handle):
    # Revalidate the window selected by UI Automation immediately before posting.
    user = api.WinDLL('user32', use_last_error=True)
    user.GetAncestor.restype = HWND
    hwnd = HWND(handle)
    owner = DWORD()
    ga_root = 2
    wm_close = 0x0010
    if (not user.IsWindowVisible(hwnd) or user.GetAncestor(hwnd, ga_root) != handle
            or not user.GetWindowThreadProcessId(hwnd, api.byref(owner)) or owner.value != pid):
        raise RuntimeError(f'expected a visible top-level window owned by app PID {pid}')
    if not user.PostMessageW(hwnd, UINT(wm_close), WPARAM(0), LPARAM(0)):
        raise api.WinError(api.get_last_error())
