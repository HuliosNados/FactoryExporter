"""Bounded data IO and no-overwrite publication; no engineering imports."""
import hashlib
import json
import os
import re
import stat
import tempfile
import time
from pathlib import Path, PurePosixPath, PureWindowsPath
from contextlib import contextmanager


def _ordinary_windows_path(value):
    """Keep extended IO spellings out of provenance and pathlib arithmetic."""
    if not isinstance(value,str):return value
    value=value.replace('/','\\')
    if value.startswith('\\\\.\\'):raise ValueError('PATH_NAMESPACE')
    if value.startswith('\\\\?\\'):
        tail=value[4:]
        if tail[:4].upper()=='UNC\\':return '\\\\'+tail[4:]
        if re.match(r'^[A-Za-z]:[\\/]',tail):return tail
        raise ValueError('PATH_NAMESPACE')
    return value


class _FilePath(type(Path())):
    """Normal display paths with extended Windows spelling only for OS calls.

    No global pathlib patch, registry setting or 8.3 alias is required. Child,
    parent and resolved paths retain this type. 248 also covers Windows' lower
    unprefixed directory-creation limit, before the usual 260-character limit.
    """
    def __init__(self,*args):
        values=[str(arg) if isinstance(arg,(PurePosixPath,PureWindowsPath)) else os.fspath(arg) for arg in args]
        if os.name=='nt':values=[_ordinary_windows_path(value) for value in values]
        super().__init__(*values)

    def __fspath__(self):
        value=str(self)
        if os.name=='nt':
            absolute=os.path.abspath(value)
            if len(absolute)>=248:
                return '\\\\?\\UNC\\'+absolute[2:] if absolute.startswith('\\\\') else '\\\\?\\'+absolute
        return value


@contextmanager
def shared_read(path):
    path=no_links(path)
    if os.name!='nt':
        with open(path,'rb') as stream:yield stream
        return
    import ctypes,msvcrt
    k=ctypes.WinDLL('kernel32',use_last_error=True)
    k.CreateFileW.argtypes=[ctypes.c_wchar_p,ctypes.c_uint32,ctypes.c_uint32,ctypes.c_void_p,ctypes.c_uint32,ctypes.c_uint32,ctypes.c_void_p]
    k.CreateFileW.restype=ctypes.c_void_p;k.CloseHandle.argtypes=[ctypes.c_void_p]
    handle=k.CreateFileW(os.fspath(path),0x80000000,0x1|0x2|0x4,None,3,0x80,None)
    if handle==ctypes.c_void_p(-1).value:raise ctypes.WinError(ctypes.get_last_error())
    try:descriptor=msvcrt.open_osfhandle(handle,os.O_RDONLY|os.O_BINARY)
    except BaseException:k.CloseHandle(handle);raise
    with os.fdopen(descriptor,'rb') as stream:yield stream


def no_links(path):
    path = _FilePath(path).absolute()
    for p in (path, *path.parents):
        try:info=p.lstat()
        except FileNotFoundError:continue
        # lstat uses the extended OS spelling for long ancestors too. Reject
        # every Windows reparse tag, including junctions, rather than allowing
        # an unrecognized tag or a failed long-path probe to look nonexistent.
        if stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0)&0x400:
            raise ValueError('REPARSE_PATH')
    return path


def source_path(path):
    """Resolve an explicitly selected source/root alias to its physical location.

    Child paths used for output still pass the strict no-reparse check in within.
    This does not authorize following links inside an untrusted imported tree.
    """
    return no_links(_FilePath(path).resolve())


def validate_source_workspace(workspace, source):
    """Prevent work files from being created inside an original project container.

    Projects may be stored below a workspace as separate input folders. The
    workspace itself must be outside the selected project's own container.
    """
    root=source_path(workspace);container=source_path(source).parent
    if root.is_relative_to(container):raise ValueError('WORKSPACE_INSIDE_SOURCE_CONTAINER')
    return root


def within(root, relative):
    root = source_path(root)
    value = str(relative)
    parts = PurePosixPath(value).parts
    if (not value or '\\' in value or ':' in value or not parts or
            PurePosixPath(value).is_absolute() or PureWindowsPath(value).is_absolute() or
            any(p in ('.', '..') or p.endswith((' ', '.')) or any(ord(c)<32 for c in p) for p in parts)):
        raise ValueError('PATH_BOUNDARY')
    path = no_links(root / value)
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError('PATH_BOUNDARY')
    return path


def relative_posix(path, root):
    """Return POSIX path of ``path`` relative to ``root`` across 8.3/case aliases.

    Resolves both paths via ``source_path`` and rejects any path outside ``root``
    with ``ValueError('PATH_BOUNDARY')``.
    """
    base = source_path(root)
    target = source_path(path)
    if os.name == 'nt':
        base_parts = base.parts
        target_parts = target.parts
        if (len(target_parts) < len(base_parts)
                or any(a.casefold() != b.casefold() for a, b in zip(base_parts, target_parts))):
            raise ValueError('PATH_BOUNDARY')
        rel_parts = target_parts[len(base_parts):]
        return PurePosixPath(*rel_parts).as_posix() if rel_parts else '.'
    if not target.is_relative_to(base):
        raise ValueError('PATH_BOUNDARY')
    return target.relative_to(base).as_posix()


def digest(path):
    path = no_links(path)
    before = path.stat()
    with path.open('rb') as f:
        result = hashlib.file_digest(f, 'sha256').hexdigest()
    after = path.stat()
    if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):
        raise ValueError('FILE_CHANGED_DURING_READ')
    return result


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def _unique(pairs):
    result = {}
    for k,v in pairs:
        if k in result:raise ValueError('DUPLICATE_JSON_KEY')
        result[k]=v
    return result


def read_json(path, limit=2*1024*1024, *, expected_sha256=None):
    """Read bounded JSON, optionally pinning the exact bytes being decoded."""
    path = no_links(path)
    with shared_read(path) as f:
        data = f.read(limit+1)
    if len(data)>limit:raise ValueError('JSON_SIZE_LIMIT')
    if expected_sha256 is not None and hashlib.sha256(data).hexdigest()!=expected_sha256:
        raise ValueError('JSON_SHA256_MISMATCH')
    return json.loads(data.decode('utf-8-sig'), object_pairs_hook=_unique,
        parse_constant=lambda x: (_ for _ in ()).throw(ValueError('NONFINITE_JSON')))


def _replace_with_retry(source, destination):
    # Windows readers and scanners can briefly deny replacement. Keep the old
    # snapshot intact and bound retries; persistent errors still reach callers.
    delays=(.01,.02,.04,.08,.10,.10,.15)
    for attempt in range(len(delays)+1):
        try:
            os.replace(source,destination)
            return
        except OSError as error:
            if os.name!='nt' or getattr(error,'winerror',None) not in (5,32,33) or attempt==len(delays):
                raise
            time.sleep(delays[attempt])
            no_links(destination)


def publish_bytes(path, data, *, immutable=False):
    path = no_links(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    no_links(path)
    # A sibling temp file keeps replacement atomic. Do not repeat long target
    # names (for example hash-named RAW objects) in the temporary basename.
    directory = os.fspath(path.parent)
    if os.name == 'nt' and not directory.startswith('\\\\?\\'):
        # mkstemp appends its filename after converting the directory to a
        # string. A short enough parent can still produce a long child path.
        directory = ('\\\\?\\UNC\\' + directory[2:] if directory.startswith('\\\\')
                     else '\\\\?\\' + directory)
    fd,name=tempfile.mkstemp(prefix='.fe-',suffix='.tmp',dir=directory)
    tmp=_FilePath(name)
    try:
        with os.fdopen(fd,'wb') as f:
            f.write(data);f.flush();os.fsync(f.fileno())
        no_links(tmp)
        if immutable:
            try:os.link(tmp,path)
            except FileExistsError:
                if path.read_bytes()!=data:raise ValueError('IMMUTABLE_CONTENT_CONFLICT')
        else:_replace_with_retry(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)


def atomic_json(path, value, *, immutable=False):
    publish_bytes(path,canonical(value)+b'\n',immutable=immutable)
