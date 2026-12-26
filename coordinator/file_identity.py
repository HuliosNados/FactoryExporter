"""Content-sensitive change tokens for verified read caches."""
import hashlib
import os
from .files import no_links, shared_read


def _windows_change_time(path):
    import ctypes
    from ctypes import wintypes

    class BasicInfo(ctypes.Structure):
        _fields_ = [(name, ctypes.c_int64) for name in
                    ('creation', 'access', 'write', 'change')] + [('attributes', wintypes.DWORD)]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                  ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                   ctypes.c_void_p, wintypes.DWORD]
    kernel.GetFileInformationByHandleEx.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.CreateFileW(os.fspath(path), 0x80, 7, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        return None
    try:
        info = BasicInfo()
        if not kernel.GetFileInformationByHandleEx(handle, 0, ctypes.byref(info), ctypes.sizeof(info)):
            return None
        return info.change if info.change > 0 else None
    finally:
        kernel.CloseHandle(handle)


def _metadata_signature(path):
    info = path.stat()
    changed = _windows_change_time(path) if os.name == 'nt' else info.st_ctime_ns
    if changed is None:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, changed


def change_signature(path, *, content=True):
    """Return metadata and content identity, or None to bypass the cache.

    ChangeTime is not a guaranteed per-write counter: the Windows regression
    demonstrated an equal timestamp after a same-length rewrite and restored
    mtime. Hash before allowing cache reuse; never replace pinned receipt
    verification with this token. Keep parsing/extraction caches, not a
    metadata-only shortcut around reading the selected file. A failed probe
    or observable change during hashing prohibits reuse.

    Set content=False only for scheduling a refresh of display data.
    """
    if not content:
        try:
            info = path.stat()
            return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
        except (OSError, ValueError):
            return None
    try:
        path = no_links(path)
        before = _metadata_signature(path)
        if before is None:
            return None
        with shared_read(path) as stream:
            content = hashlib.file_digest(stream, 'sha256').hexdigest()
        after = _metadata_signature(path)
        if before != after:
            return None
        return (*before, content)
    except (OSError, ValueError):
        return None
