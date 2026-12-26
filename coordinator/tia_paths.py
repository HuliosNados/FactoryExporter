"""Read-only path selection for Siemens' project directory length limit.

Only an already-existing Windows 8.3 directory name may shorten a route. Source
requests keep their original provenance; no filesystem aliases are created.
"""
import ctypes
import os
from pathlib import Path

from .files import no_links


def _short_directory(directory):
    """Read an existing Windows short name; never enable or create 8.3 names."""
    if os.name != 'nt':
        return None
    try:
        from ctypes import wintypes
        function = ctypes.WinDLL('kernel32', use_last_error=True).GetShortPathNameW
        function.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        function.restype = wintypes.DWORD
        required = function(str(directory), None, 0)
        if not required:
            return None
        for _ in range(2):
            buffer = ctypes.create_unicode_buffer(required)
            written = function(str(directory), buffer, required)
            if not written:
                return None
            if written < required:
                return buffer.value
            required = written + 1
    except (OSError, AttributeError):
        pass
    return None


def same_source_path(a, b):
    """True only for two existing, non-reparse routes to the same source file.

    Windows handles case/separator equivalence and 8.3 names through file
    identity. The parent must also be the same container directory. Missing
    paths never pass, even when their strings are identical. Equal basenames,
    bytes and hashes do not establish this identity.
    """
    try:
        first, second = no_links(a), no_links(b)
        return (first.is_file() and second.is_file()
                and os.path.samefile(first, second)
                and os.path.samefile(first.parent, second.parent))
    except (OSError, ValueError, TypeError):
        return False


def select_open_path(source, max_directory=143):
    """Return original/open routes after checking directory length and identity."""
    if type(max_directory) is not int or max_directory < 1:
        raise ValueError('TIA_PROJECT_PATH_LIMIT_INVALID')
    original_text = str(source)
    original = no_links(source)
    if not original.is_file():
        raise ValueError('TIA_PROJECT_SOURCE_NOT_FOUND: ' + original_text)
    directory_length = len(str(original.parent))
    if directory_length <= max_directory:
        return {'original_path': original_text, 'open_path': original_text, 'shortened': False}

    def rejected():
        return ValueError(
            'TIA_PROJECT_PATH_TOO_LONG: длина каталога проекта '
            f'{directory_length}, ограничение Siemens {max_directory}. '
            'Подходящее существующее короткое имя 8.3 недоступно или не подтверждено: '
            + str(original.parent))

    # Shorten only the directory: a short descriptor filename can lose its
    # Siemens extension (.ap15_1, for example) and must not be substituted.
    shortened = _short_directory(original.parent)
    if not shortened:
        raise rejected()
    try:
        candidate = no_links(Path(shortened) / original.name)
        if (len(str(candidate.parent)) > max_directory
                or candidate.suffix != original.suffix
                or not os.path.samefile(original.parent, candidate.parent)
                or not same_source_path(original, candidate)):
            raise rejected()
    except (OSError, ValueError):
        raise rejected() from None
    return {'original_path': original_text, 'open_path': str(candidate), 'shortened': True}
