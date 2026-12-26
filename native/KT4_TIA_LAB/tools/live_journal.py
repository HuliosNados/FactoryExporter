"""Read an immutable atomic journal snapshot without blocking Windows replacement."""
import ctypes
import json
import os
import time
from contextlib import contextmanager
from ctypes import wintypes

MAX_JOURNAL_BYTES = 8 * 1024 * 1024


def latest_operation(current, observed):
    """Prefer the later complete journal; a late read cannot regress a polled ID."""
    current = current if isinstance(current, dict) else None
    observed = observed if isinstance(observed, dict) else None
    if current is None:
        return observed
    if observed is not None:
        current_id, observed_id = current.get('operation_id'), observed.get('operation_id')
        if type(current_id) is int and type(observed_id) is int and current_id < observed_id:
            return observed
    return current


@contextmanager
def open_delete_shared(path):
    if os.name != "nt":
        with open(path, "rb") as stream:
            yield stream
        return
    import msvcrt
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                  ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    # A reader keeps its opened snapshot; the writer can replace the directory entry.
    for attempt in range(20):
        handle = kernel.CreateFileW(str(path), 0x80000000, 0x1 | 0x2 | 0x4, None, 3, 0x80, None)
        if handle != ctypes.c_void_p(-1).value:
            break
        error = ctypes.get_last_error()
        # ReplaceFile can briefly own the entry; never retry a genuine access-denied error.
        if error not in (2, 32, 33) or attempt == 19:
            raise ctypes.WinError(error)
        time.sleep(0.005)
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        kernel.CloseHandle(handle)
        raise
    # The CRT descriptor now owns the Windows handle, including on exceptions.
    try:
        stream = os.fdopen(descriptor, "rb")
    except BaseException:
        os.close(descriptor)
        raise
    with stream:
        yield stream


def read_live_json(path):
    with open_delete_shared(path) as stream:
        size = os.fstat(stream.fileno()).st_size
        if size > MAX_JOURNAL_BYTES:
            raise ValueError("LIVE_JOURNAL_SIZE_LIMIT")
        data = stream.read(size + 1)
    if len(data) > MAX_JOURNAL_BYTES:
        raise ValueError("LIVE_JOURNAL_SIZE_LIMIT")
    return json.loads(data.decode("utf-8-sig"))
