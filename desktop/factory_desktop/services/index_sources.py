"""Exact, receipt-bound source jumps for every indexed RAW file."""
from pathlib import Path
from coordinator.pack_catalog import Catalog
from .pack_payloads import resolve_payloads


def source_record(catalog,hit,workspace):
    pid=hit['project_pack_id'];version=catalog.get_version(hit['version_id'])
    if version['project_pack_id']!=pid:raise ValueError('Версия принадлежит другому проекту.')
    member=hit.get('provenance',{}).get('member')
    member_norm=str(member or '').replace('\\','/').casefold()
    member_name=Path(member_norm).name if member_norm else ''
    def _fast_match(candidate):
        if not member_norm:return True
        c=str(candidate or '').replace('\\','/').casefold()
        return c==member_norm or c.endswith('/'+member_norm) or (member_name and Path(c).name==member_name)
    refs=[ref for ref in resolve_payloads(catalog,version,workspace,member_filter=_fast_match)
          if member in (ref.get('original_member'),ref.get('relative_path'),ref.get('path'))]
    if len(refs)!=1 or refs[0]['sha256']!=hit['raw_sha256']:
        raise ValueError('Точный источник индекса не найден в выбранной версии.')
    ref=refs[0];path=ref['source']
    # The selected preview hashes its displayed bytes in one cancellable pass.
    # Binding this record must not hash a large source two additional times.
    if path.stat().st_size!=ref['bytes']:
        raise ValueError('Исходный файл изменился после выгрузки.')
    return dict(id='index-source:'+version['version_id']+':'+str(member),project_id=pid,
        name=Path(str(member).replace('\\','/')).name,path=str(path),sha256=ref['sha256'],
        size_bytes=ref['bytes'],format=path.suffix.lstrip('.').upper(),trust='ACCEPTED_SEALED',
        metadata=dict(index_library_root=str(catalog.root),index_version_id=version['version_id'],
                      index_member=member,evidence_status='VERIFIED'))


def verify_source_record(raw,workspace):
    metadata=raw['metadata'];catalog=Catalog(metadata['index_library_root'])
    record=source_record(catalog,dict(project_pack_id=raw['project_id'],version_id=metadata['index_version_id'],
        raw_sha256=raw['sha256'],provenance=dict(member=metadata['index_member'])),workspace)
    return Path(record['path']),record['sha256'],record['size_bytes']
