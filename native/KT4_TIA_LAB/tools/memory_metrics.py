"""Read-only Win32 process/system counters. Private commit is not physical RAM."""
import ctypes
from ctypes import wintypes as w
from resource_guard import system_memory


class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
    _fields_ = [('cb', w.DWORD), ('PageFaultCount', w.DWORD)] + [
        (n, ctypes.c_size_t) for n in ('PeakWorkingSetSize', 'WorkingSetSize',
        'QuotaPeakPagedPoolUsage', 'QuotaPagedPoolUsage', 'QuotaPeakNonPagedPoolUsage',
        'QuotaNonPagedPoolUsage', 'PagefileUsage', 'PeakPagefileUsage', 'PrivateUsage')]


class PERFORMANCE_INFORMATION(ctypes.Structure):
    _fields_ = [('cb', w.DWORD)] + [(n, ctypes.c_size_t) for n in (
        'CommitTotal', 'CommitLimit', 'CommitPeak', 'PhysicalTotal', 'PhysicalAvailable',
        'SystemCache', 'KernelTotal', 'KernelPaged', 'KernelNonpaged', 'PageSize')] + [
        (n, w.DWORD) for n in ('HandleCount', 'ProcessCount', 'ThreadCount')]


def process_memory(pid):
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    p = ctypes.WinDLL('psapi', use_last_error=True)
    k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]; k.OpenProcess.restype = w.HANDLE
    k.CloseHandle.argtypes = [w.HANDLE]; k.CloseHandle.restype = w.BOOL
    p.GetProcessMemoryInfo.argtypes = [w.HANDLE, ctypes.c_void_p, w.DWORD]
    p.GetProcessMemoryInfo.restype = w.BOOL
    handle = k.OpenProcess(0x1000, False, pid)
    if not handle:
        return dict(pid=pid, counter_error=ctypes.get_last_error())
    try:
        counters = PROCESS_MEMORY_COUNTERS_EX(); counters.cb = ctypes.sizeof(counters)
        if not p.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            return dict(pid=pid, counter_error=ctypes.get_last_error())
        image = ctypes.create_unicode_buffer(32768); length = w.DWORD(len(image))
        k.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
        k.QueryFullProcessImageNameW.restype = w.BOOL
        image_ok = k.QueryFullProcessImageNameW(handle,0,image,ctypes.byref(length))
        return dict(pid=pid, image_path=image.value if image_ok else None, private_bytes=counters.PrivateUsage,
            working_set_bytes=counters.WorkingSetSize, private_commit_bytes=counters.PagefileUsage,
            peak_working_set_bytes=counters.PeakWorkingSetSize)
    finally:
        k.CloseHandle(handle)


def system_counters():
    result = system_memory()
    p = ctypes.WinDLL('psapi', use_last_error=True)
    p.GetPerformanceInfo.argtypes = [ctypes.POINTER(PERFORMANCE_INFORMATION), w.DWORD]
    p.GetPerformanceInfo.restype = w.BOOL
    counters = PERFORMANCE_INFORMATION(); counters.cb = ctypes.sizeof(counters)
    if not p.GetPerformanceInfo(ctypes.byref(counters), counters.cb):
        raise ctypes.WinError(ctypes.get_last_error())
    result.update(commit_bytes=counters.CommitTotal*counters.PageSize,
        commit_limit_bytes=counters.CommitLimit*counters.PageSize,
        commit_peak_bytes=counters.CommitPeak*counters.PageSize)
    return result


def job_sample(guardian, worker_pid, portal_pid=None):
    processes = [dict(process_memory(pid), role='worker' if pid == worker_pid else
        'portal' if pid == portal_pid else 'owned_child') for pid in sorted(guardian.pids())]
    missing = any('counter_error' in p for p in processes)
    return dict(system=system_counters(), processes=processes,
        job=dict(guardian.memory_info(), private_bytes=sum(p.get('private_bytes', 0) for p in processes),
            private_commit_bytes=sum(p.get('private_commit_bytes', 0) for p in processes),
            working_set_sum_bytes=sum(p.get('working_set_bytes', 0) for p in processes),
            current_commit_basis='SUM_CURRENT_OWN_JOB_PROCESS_PRIVATE_COMMIT',
            working_set_basis='SUM_PROCESS_WS_SHARED_PAGES_MAY_BE_COUNTED_MORE_THAN_ONCE',
            counters_complete=not missing))
