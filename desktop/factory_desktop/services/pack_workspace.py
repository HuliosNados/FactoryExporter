"""Receipt-proven workspace ownership and verified RAW lookups."""
import json,sqlite3,threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from contextlib import closing
from coordinator.files import within,no_links,digest,read_json,canonical,relative_posix
from coordinator.classic_legacy import path_key
from coordinator.file_identity import change_signature
from coordinator.pack_catalog import Catalog,DATABASE,MARKER
from factory_desktop.workers.cancellation import check_cancelled

QUEUE='state/jobs/queue.sqlite'
_ABSENT=object()
_CACHE=OrderedDict()
_CACHE_LOCK=threading.RLock()
_CACHE_GENERATION=0
_MAX_ENTRIES=8


class VersionFiles:
    """Track the files that authorize a version lookup, before they are read."""

    def __init__(self):
        self._signatures={}

    @staticmethod
    def _probe(path,optional,directory):
        try:
            if optional or directory:
                info=no_links(path).stat()
                if directory:return info.st_dev,info.st_ino
            return change_signature(path)
        except FileNotFoundError:
            return _ABSENT if optional else None
        except (OSError,ValueError):
            return None

    def watch(self,path,*,optional=False,directory=False):
        """Record identity for a required file or an optional path that may appear."""
        key=(path,optional,directory)
        if key not in self._signatures:self._signatures[key]=self._probe(*key)

    def sqlite(self,path,*,optional=False):
        """Include SQLite sidecars so commits and journal recovery invalidate lookups."""
        self.watch(path,optional=optional)
        for suffix in ('-wal','-journal'):
            self.watch(path.with_name(path.name+suffix),optional=True)

    def unchanged(self):
        """Permit reuse only while every recorded dependency can still be verified."""
        return all(signature is not None and self._probe(*key)==signature
                   for key,signature in self._signatures.items())


def clear_cache():
    """Evict verified version lookups, including work begun before invalidation."""
    global _CACHE_GENERATION
    with _CACHE_LOCK:
        _CACHE.clear()
        _CACHE_GENERATION+=1


def invalidate_version(library_root,version_id):
    """Evict the version after a pinned member fails its read or hash check."""
    global _CACHE_GENERATION
    with _CACHE_LOCK:
        for key in tuple(_CACHE):
            if key[0]==str(library_root) and key[2]==version_id:_CACHE.pop(key)
        _CACHE_GENERATION+=1


def _version_pin(version):
    return (version.get('project_pack_id'),version['receipt_sha256'],canonical(version['locator']),
            canonical(version.get('metadata',{}).get('receipt_reference')))


def cached_version(library_root,workspace,version_id,kind,build,*,selected=None):
    """Reuse a verified context or index while its selected pin and files agree.

    A preview can start with just a library and version ID. Its cached version
    is still bound to the authoritative catalogue, including the marker and
    SQLite files. Builders perform full verification without holding the lock.
    """
    check_cancelled()
    key=(str(library_root or ''),str(workspace or ''),version_id,kind)
    pin=_version_pin(selected) if selected is not None else None
    with _CACHE_LOCK:
        generation=_CACHE_GENERATION
        entry=_CACHE.get(key)
    if entry is not None:
        stored_pin,files,value=entry
        valid=(pin is None or pin==stored_pin) and files.unchanged()
        with _CACHE_LOCK:
            if _CACHE.get(key) is entry:
                if valid:
                    check_cancelled()
                    _CACHE.move_to_end(key)
                    return value
                _CACHE.pop(key)

    files=VersionFiles()
    catalog=None
    if library_root is not None:
        root=no_links(library_root).resolve()
        files.watch(no_links(library_root),directory=True)
        files.watch(root/MARKER)
        files.sqlite(root/DATABASE)
        catalog=Catalog(root)
    version=selected if selected is not None else catalog.get_version(version_id)
    value=build(catalog,version,files)
    check_cancelled()
    if files.unchanged():
        with _CACHE_LOCK:
            if generation==_CACHE_GENERATION:
                _CACHE[key]=(_version_pin(version),files,value)
                _CACHE.move_to_end(key)
                while len(_CACHE)>_MAX_ENTRIES:_CACHE.popitem(last=False)
    return value


def _local_workspace_candidates(library_root,seen,files):
    """Return sibling or colocated workspaces near library_root that hold job history."""
    library_path = no_links(library_root).resolve()
    for probe in (library_path.parent / 'workspace', library_path / 'workspace', library_path):
        if files is not None:files.watch(probe,optional=True,directory=True)
        try:
            resolved = no_links(probe).resolve()
        except (ValueError, OSError):
            continue
        key = path_key(str(resolved))
        if key in seen:continue
        if files is not None:files.sqlite(resolved/QUEUE,optional=True)
        if (resolved/QUEUE).is_file():
            seen.add(key)
            yield resolved


def _legacy_locator(version):
    locator=version.get('locator') or {}
    if locator.get('kind')!='workspace_legacy':raise ValueError('Версия не относится к рабочей истории.')
    if not locator.get('origin_workspace'):raise ValueError('В версии не сохранена исходная рабочая папка. Нужен импорт полного RAW-пакета.')
    return locator


def legacy_workspace(workspace,version,library_root=None):
    """Return the directory whose queue and original receipt prove ownership."""
    current=no_links(workspace).resolve();locator=_legacy_locator(version)
    # An unchanged path is not proof of ownership: a directory can be replaced
    # while keeping its name. Verify the pinned job and receipt whenever a
    # managed library is available, even for the original workspace path.
    if library_root is None:
        if path_key(str(current))==path_key(locator['origin_workspace']):return current
        raise ValueError('Для восстановления принадлежности выберите библиотеку с проверенной копией квитанции.')
    return legacy_owner(workspace,version,Catalog(library_root)).workspace


@dataclass(frozen=True)
class LegacyOwner:
    """History row and parsed receipt pinned to a single verified workspace."""
    workspace: Path
    row: tuple
    request: dict
    receipt: dict
    receipt_path: Path
    receipt_reference: dict


def legacy_owner(workspace,version,catalog,files=None):
    """Check registered identity and find a queue with the exact original receipt."""
    from .pack_payloads import receipt_for_version
    current=no_links(workspace).resolve();locator=_legacy_locator(version)
    saved=catalog.get_version(version['version_id'])
    if (saved['project_pack_id']!=version['project_pack_id'] or saved['receipt_sha256']!=version['receipt_sha256'] or canonical(saved['locator'])!=canonical(locator)):
        raise ValueError('Выбранная версия не совпадает с зарегистрированной. Обновите каталог.')
    receipt,receipt_path=receipt_for_version(catalog,saved,files=files);failures=[]
    if receipt.get('job_id')!=locator.get('job_id'):raise ValueError('Квитанция принадлежит другому заданию; восстановление запрещено.')
    seen={path_key(str(current))}
    origin=no_links(locator['origin_workspace'])
    origin_path=origin.resolve()
    if files is not None:
        files.watch(no_links(workspace),optional=True,directory=True)
        files.watch(origin,optional=True,directory=True)
    def candidates():
        yield current
        yield from _local_workspace_candidates(catalog.root,seen,files)
        if path_key(str(origin_path)) not in seen:yield origin_path
    for candidate in candidates():
        try:
            if files is not None:files.sqlite(candidate/QUEUE,optional=True)
            database=within(candidate,QUEUE)
            if not database.is_file():raise ValueError('нет истории заданий '+str(database))
            with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True)) as db:
                row=db.execute('SELECT id,state,request,details,updated FROM jobs WHERE id=?',(locator['job_id'],)).fetchone()
            if row is None:raise ValueError('задание '+locator['job_id']+' не найдено')
            _,state,request,details,_=row;request=json.loads(request);details=json.loads(details)
            if state not in ('SUCCEEDED','PARTIAL') or details.get('sealed') is not True or details.get('cleanup_proven') is not True:raise ValueError('задание не имеет подтверждённой завершённой квитанции')
            ref=details.get('receipt') or {}
            if ref.get('sha256')!=version['receipt_sha256'] or request!=receipt['request']:raise ValueError('идентичность задания или SHA-256 квитанции не совпала')
            path=within(candidate,ref['path'])
            if files is not None:files.watch(path,optional=True)
            if not path.is_file():raise ValueError('нет квитанции '+str(path))
            if digest(path)!=version['receipt_sha256']:raise ValueError('SHA-256 исходной квитанции не совпал: '+str(path))
            return LegacyOwner(candidate,row,request,receipt,receipt_path,saved['metadata']['receipt_reference'])
        except (ValueError,OSError,sqlite3.Error,KeyError) as error:failures.append(str(candidate)+': '+str(error))
    raise ValueError('RAW не перепривязан: '+ '; '.join(failures)+'. Укажите прежнюю рабочую папку либо импортируйте полный RAW-пакет. Исходные ссылки сохранены.')


def classic_path_map(library_root,receipt,*,files=None):
    """Verify the exact Classic completion marker before any path remapping.

    A partially present copied output must not silently fall back to the
    original. A separate catalogue with no copied output can still use the
    original, but only with the pinned historical marker.
    """
    if library_root is None:return None
    result=receipt['result'];destination=no_links(receipt['request']['delivery']['destination']).resolve();output=no_links(result['output_path']).resolve()
    relative=relative_posix(output,destination);target=within(library_root,relative)
    original=within(output,'STEP7_EXPORT_COMPLETE.json')
    # Windows 8.3 names and their long spelling can denote the same file.
    # Compare the recorded exact path first, then resolve only absolute
    # completion-marker candidates, retaining reparse and boundary checks.
    def is_marker_pin(ref):
        recorded=ref['path']
        if path_key(recorded)==path_key(str(original)):return True
        candidate=Path(recorded)
        if not candidate.is_absolute() or candidate.name.casefold()!=original.name.casefold():return False
        return path_key(str(no_links(candidate).resolve()))==path_key(str(original))
    pins=[ref for ref in result['raw_files'] if is_marker_pin(ref)]
    if len(pins)!=1:raise ValueError('Квитанция не содержит однозначный маркер завершения RAW: '+str(original))
    if files is not None:
        for directory in (Path(receipt['request']['delivery']['destination']),Path(result['output_path']),target):
            files.watch(directory,optional=True,directory=True)
    copied=target.exists() and path_key(str(target.resolve()))!=path_key(str(output))
    marker=within(target,'STEP7_EXPORT_COMPLETE.json') if copied else original
    if files is not None:files.watch(marker)
    if not marker.is_file():raise FileNotFoundError('Маркер завершения RAW отсутствует: '+str(marker))
    if marker.stat().st_size!=pins[0]['bytes'] or digest(marker)!=pins[0]['sha256']:
        raise ValueError(('Копия маркера завершения RAW изменилась: ' if copied else 'Маркер завершения RAW изменился: ')+str(marker)+'. Историческая квитанция сохранена. Выберите другую версию или восстановите точную архивную копию.')
    if not copied:return None
    from .pack_payloads import _make_fast_within
    out_resolved, check_out = _make_fast_within(output)
    _, check_target = _make_fast_within(target)
    out_prefix = str(out_resolved).replace('\\', '/').rstrip('/')
    out_prefix_cf = out_prefix.casefold()
    def mapped(path):
        raw_s = str(path).replace('\\', '/').rstrip('/')
        raw_cf = raw_s.casefold()
        if raw_cf == out_prefix_cf:
            return target
        if raw_cf.startswith(out_prefix_cf + '/') and '/..' not in raw_s and '/../' not in raw_s:
            member = raw_s[len(out_prefix) + 1:]
            try:
                check_out(member)
                return check_target(member)
            except ValueError:
                pass
        source=no_links(path).resolve();member=relative_posix(source,output)
        return target if member=='.' else within(target,member)
    return mapped


def attach_classic_context(prior,version,library_root,workspace,path_map):
    if path_map:
        def remap(relative,row):
            result=dict(row)
            keys=('File',) if relative=='BLOCK_EXPORT_STATUS.csv' and str(row.get('Status','')).startswith('OK_') else ('SourceDirectory','SymbolFile') if relative=='STEP7_PROGRAM_INSTANCES.csv' else ()
            for key in keys:
                if row.get(key):result[key]=str(path_map(row[key]))
            return result
        prior['remap_csv_row']=remap
    if library_root:
        prior['adapt_raws']=lambda raws:annotate_legacy_raws(library_root,version,workspace,raws)
    return prior


def annotate_legacy_raws(library_root,version,workspace,raws):
    """Link displayed RAW records to the verified package by physical path."""
    from .pack_payloads import payload_index
    _,refs=payload_index(library_root,workspace,version['version_id'],selected=version);result=[]
    for raw in raws:
        ref=refs.get(path_key(raw['path']))
        if ref is None:raise ValueError('Файл просмотра отсутствует в выбранной квитанции: '+raw['path'])
        result.append(dict(raw,metadata={**raw.get('metadata',{}),'legacy_library_root':str(library_root),'legacy_version_id':version['version_id'],'legacy_member':ref['relative_path']}))
    return result


def verify_legacy_member(raw,workspace):
    """Check selected membership and recheck the selected path before reading."""
    from .pack_payloads import payload_index
    metadata=raw['metadata']
    refs,_=payload_index(metadata['legacy_library_root'],workspace,metadata['legacy_version_id'])
    ref=refs.get(metadata['legacy_member'])
    if ref is None:raise ValueError('Файл не найден в выбранной сохранённой версии RAW.')
    if path_key(str(ref['source']))!=path_key(raw['path']) or ref['sha256']!=raw['sha256']:raise ValueError('Принадлежность файла сохранённой версии или SHA-256 изменились.')
    original=Path(ref['original_member'])
    if original.is_absolute() and path_key(original)!=path_key(ref['source']):no_links(original)
    return no_links(ref['source']),ref['sha256'],ref['bytes']
