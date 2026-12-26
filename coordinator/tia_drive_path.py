"""Temporary session DOS drive routes, without filesystem aliases or copies.

The context must enclose native execution AND its audit. DefineDosDevice routes
are session-visible, not process-private, and can survive a process crash until
the logon session ends. This module never adopts or removes an unowned route.
"""
import ctypes
import os
from contextlib import contextmanager
from pathlib import Path
from threading import RLock

from .files import no_links

_CONTEXT_LOCK = RLock()


def _kernel():
    if os.name != 'nt':
        raise ValueError('TIA_DOS_DRIVE_WINDOWS_REQUIRED')
    from ctypes import wintypes
    dll = ctypes.WinDLL('kernel32', use_last_error=True)
    dll.GetLogicalDrives.argtypes = []
    dll.GetLogicalDrives.restype = wintypes.DWORD
    dll.QueryDosDeviceW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    dll.QueryDosDeviceW.restype = wintypes.DWORD
    dll.DefineDosDeviceW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR]
    dll.DefineDosDeviceW.restype = wintypes.BOOL
    return dll


def _logical_drives():
    mask = _kernel().GetLogicalDrives()
    if not mask:
        raise ctypes.WinError(ctypes.get_last_error())
    return mask


def _query_device(drive):
    dll = _kernel()
    size = 1024
    while size <= 65536:
        buffer = ctypes.create_unicode_buffer(size)
        length = dll.QueryDosDeviceW(drive, buffer, size)
        if length:
            return [target for target in buffer[:length].split('\0') if target]
        error = ctypes.get_last_error()
        if error == 2:  # ERROR_FILE_NOT_FOUND: unused, not an unreadable mapping.
            return []
        if error != 122:  # ERROR_INSUFFICIENT_BUFFER
            raise ctypes.WinError(error)
        size *= 2
    raise ValueError('TIA_DOS_DRIVE_QUERY_LIMIT')


def _define_device(drive, target, remove=False):
    # RAW_TARGET_PATH | NO_BROADCAST_SYSTEM. Removal also requires an EXACT
    # target match, never a stack pop that could remove another owner's route.
    flags = 0x1 | 0x8 | ((0x2 | 0x4) if remove else 0)
    if not _kernel().DefineDosDeviceW(flags, drive, target):
        raise ctypes.WinError(ctypes.get_last_error())


def _same_route(original, opened):
    try:
        original, opened = no_links(original), no_links(opened)
        return (original.is_file() and opened.is_file()
                and original.name == opened.name
                and os.path.samefile(original, opened)
                and os.path.samefile(original.parent, opened.parent))
    except (OSError, ValueError):
        return False


@contextmanager
def source_drive_path(source):
    """Yield a verified X:/descriptor route and remove only our exact mapping.

    Existing logical/device drive names are excluded; a second check immediately
    precedes creation and an ownership check follows it. Windows has no exclusive
    DefineDosDevice create primitive. A collision/change fails closed; no foreign
    mapping is overwritten deliberately or removed to force cleanup. Record the
    yielded drive and target if crash recovery may be needed.
    """
    original = no_links(source).resolve()
    if not original.is_file():
        raise ValueError('TIA_DOS_DRIVE_SOURCE_NOT_FOUND: ' + str(original))
    parent = str(original.parent)
    if len(parent) < 3 or parent[1:3] != ':\\':
        raise ValueError('TIA_DOS_DRIVE_LOCAL_SOURCE_REQUIRED')
    target = '\\??\\' + parent
    with _CONTEXT_LOCK:
        mask = _logical_drives()
        drive = None
        for letter in reversed('DEFGHIJKLMNOPQRSTUVWXYZ'):
            candidate = letter + ':'
            if not mask & (1 << (ord(letter) - ord('A'))) and not _query_device(candidate):
                drive = candidate
                break
        if drive is None:
            raise ValueError('TIA_DOS_DRIVE_UNAVAILABLE')
        if (_logical_drives() & (1 << (ord(drive[0]) - ord('A')))) or _query_device(drive):
            raise ValueError('TIA_DOS_DRIVE_OWNERSHIP: drive claimed before creation: ' + drive)
        _define_device(drive, target)
        try:
            if _query_device(drive) != [target]:
                raise ValueError('TIA_DOS_DRIVE_OWNERSHIP: mapping changed during creation: ' + drive)
            opened = drive + '/' + original.name
            if not _same_route(original, opened):
                raise ValueError('TIA_DOS_DRIVE_IDENTITY: ' + drive)
            yield {'source_path': opened, 'source_original_path': str(original),
                   'source_mode': 'ORIGINAL', 'copy_open_mode': 'PRIMARY',
                   'source_path_route': 'DOS_DRIVE', 'source_drive': drive,
                   'source_drive_target': target}
        finally:
            current = _query_device(drive)
            # A concurrent creator can have occupied this formerly unused
            # name just before our API call. Roll back only our unique top
            # definition, exposing the untouched foreign definition below it.
            # A foreign top or ambiguous repeated target is never removed.
            if not current or current[0] != target or current.count(target) != 1:
                raise ValueError('TIA_DOS_DRIVE_OWNERSHIP: cleanup refused for changed mapping: ' + drive)
            _define_device(drive, target, remove=True)
            remaining = _query_device(drive)
            if remaining != current[1:]:
                raise ValueError('TIA_DOS_DRIVE_OWNERSHIP: mapping changed during cleanup: ' + drive)
