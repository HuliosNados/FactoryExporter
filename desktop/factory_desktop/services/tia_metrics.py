"""Read-only receipt-pinned TIA identity counts, never error-event counts."""
import json
from collections import OrderedDict
from pathlib import Path
from threading import Lock

from coordinator.files import within
from coordinator.contracts import TERMINAL
from coordinator.tia_xml_attempts import JOURNAL, SCOPE, read_attempts
from .classic_history import _read_pinned
from .job_metrics import _is_tia,_validated_tia_counts

RECEIPT_LIMIT=64*1024*1024
OBJECT_LIMIT=128*1024*1024
_CACHE=OrderedDict()
_CACHE_LOCK=Lock()
_CACHE_SIZE=128


def _unknown():
    return dict(total=None,success=None,errors=None,skipped=None,remaining=None,
                unit='объектов TIA',protected_excluded=None)


def _signature(path):
    info=path.stat()
    return (info.st_size,info.st_mtime_ns,info.st_ctime_ns,info.st_ino)


def _signatures(workspace,paths):
    return tuple((key,_signature(within(workspace,key))) for key in paths)


def _receipt_counts(workspace,row):
    details=row.get('details') or {}
    ref=details['receipt'];job=row['job_id']
    key=(str(workspace),job,ref['sha256'],ref['path'],row.get('state'))
    receipt_path=within(workspace,ref['path'])
    with _CACHE_LOCK:
        entry=_CACHE.get(key)
    if entry is not None:
        signatures,counts=entry
        if _signatures(workspace,[p for p,_ in signatures])==signatures:
            with _CACHE_LOCK:
                if key in _CACHE:_CACHE.move_to_end(key)
            return dict(counts)
        with _CACHE_LOCK:_CACHE.pop(key,None)
    receipt_signature=_signature(receipt_path)
    receipt=json.loads(_read_pinned(receipt_path,ref['sha256'],RECEIPT_LIMIT).decode('utf-8-sig'))
    if not isinstance(receipt,dict):raise ValueError('TIA_METRICS_RECEIPT_TYPE')
    if (receipt.get('schema')!='factory-job-receipt-v2' or receipt.get('job_id')!=job
            or receipt.get('execution_kind')!='NATIVE' or receipt.get('native_verified') is not True
            or receipt.get('audit',{}).get('verified') is not True
            or receipt.get('audit',{}).get('kind')!='NATIVE'
            or receipt.get('request',{}).get('request_id')!=job
            or receipt.get('request',{}).get('source',{}).get('format')!='TIA_PORTAL'):
        raise ValueError('TIA_METRICS_RECEIPT_CONTEXT')
    result=receipt['result']
    if result.get('schema')!='factory-tia-v17-result-v1':raise ValueError('TIA_METRICS_RESULT_SCHEMA')
    members=result['files']
    refs=[item for item in members if Path(item['path']).name=='objects.jsonl']
    if not refs or len({item['path'] for item in members})!=len(members):raise ValueError('TIA_METRICS_MEMBER_SET')
    expected=result['verified_objects']
    if not isinstance(expected,list) or not all(isinstance(oid,str) and oid for oid in expected):
        raise ValueError('TIA_METRICS_VERIFIED_IDENTITIES')
    verified=set(expected);exported=set();failed=set();unsupported=set();protected=set();hardware=set();observed=set();xml_claims=set()
    signatures=[(ref['path'],receipt_signature)]
    for member in refs:
        path=within(workspace,member['path']);signatures.append((member['path'],_signature(path)))
        data=_read_pinned(path,member['sha256'],OBJECT_LIMIT)
        if len(data)!=member['bytes']:raise ValueError('TIA_METRICS_MEMBER_SIZE')
        for line in data.decode('utf-8-sig').splitlines():
            if not line.strip():continue
            obj=json.loads(line);oid=obj['object_id']
            if not isinstance(oid,str) or not oid:raise ValueError('TIA_METRICS_OBJECT_ID')
            if obj.get('know_how_protected') is True:protected.add(oid)
            if obj.get('role')=='NATIVE_HARDWARE_EXPORT':hardware.add(oid)
            observed.add(oid)
            status=obj.get('status')
            if status=='EXPORTED':exported.add(oid)
            elif status=='EXPORT_FAILED':failed.add(oid)
            elif status=='UNSUPPORTED':unsupported.add(oid)
            if status in ('EXPORTED','EXPORT_FAILED') and obj.get('role')!='NATIVE_HARDWARE_EXPORT':xml_claims.add(oid)
    if not verified.issubset(exported):raise ValueError('TIA_METRICS_VERIFIED_OBJECT_MISSING')
    counts={**_unknown(),'success':len(verified-protected-hardware),'errors':len(failed-verified-protected-hardware),
            'skipped':len(unsupported-verified-failed-protected-hardware),'protected_excluded':len(protected),
            'schema':'factory-tia-public-counts-v1','evidence':'VERIFIED_RECEIPT'}
    # New workers seal the invocation stream separately from traversal objects.
    # Every report must carry that proof; a mixed old/new receipt stays unknown.
    member_map={item['path']:item for item in members}
    if any(Path(item['path']).name==JOURNAL for item in members):
        attempted=set();succeeded=set();attempt_failed=set();complete=True
        expected_journals=set()
        for objects_ref in refs:
            parent=Path(objects_ref['path']).parent
            journal_key=(parent/JOURNAL).as_posix();worker_key=(parent/'worker_result.json').as_posix()
            expected_journals.add(journal_key)
            def pinned_member(key):
                item=member_map[key];path=within(workspace,key)
                signatures.append((key,_signature(path)))
                data=_read_pinned(path,item['sha256'],OBJECT_LIMIT)
                if len(data)!=item['bytes']:raise ValueError('TIA_METRICS_MEMBER_SIZE')
                return data
            worker=json.loads(pinned_member(worker_key).decode('utf-8-sig'))
            projection=read_attempts(pinned_member(journal_key),worker['xml_export_attempts'])
            complete &= projection['complete'] and worker.get('run_state') in ('COMPLETED','COMPLETED_WITH_GAPS')
            attempted.update(oid for oid,_ in projection['attempted'])
            succeeded.update(oid for oid,_ in projection['succeeded'])
            attempt_failed.update(oid for oid,_ in projection['failed'])
            protected.update(oid for oid,_ in projection['protected'])
        if {item['path'] for item in members if Path(item['path']).name==JOURNAL}!=expected_journals:
            raise ValueError('TIA_METRICS_XML_REPORT_SET')
        if attempted & hardware or not attempted.issubset(observed) or not succeeded.issubset(verified) or not xml_claims.issubset(attempted):
            raise ValueError('TIA_METRICS_XML_OBJECT_EVIDENCE')
        public_attempted=attempted-protected
        success=succeeded-protected
        errors=attempt_failed-succeeded-protected
        counts.update(success=len(success),errors=len(errors),skipped=len(unsupported-attempted-protected),
                      protected_excluded=len(protected),scope=SCOPE)
        # Failed supplements without a saved report cannot close all invocations.
        complete &= result.get('native_calls',len(refs))==len(refs)
        if complete and row.get('state') in TERMINAL and public_attempted==success|errors:
            counts.update(total=len(public_attempted),remaining=0)
    signatures=tuple(signatures)
    if _signatures(workspace,[p for p,_ in signatures])!=signatures:
        raise ValueError('TIA_METRICS_EVIDENCE_CHANGED_DURING_READ')
    # Current v1 receipts establish observed exports, not a complete native
    # child inventory. result.remaining counts unsupported, not unfinished work.
    # A successful supplement supersedes the earlier failed/unsupported claim
    # for that exact identity. An unresolved export failure outranks unsupported.
    with _CACHE_LOCK:
        _CACHE[key]=(signatures,tuple(counts.items()));_CACHE.move_to_end(key)
        while len(_CACHE)>_CACHE_SIZE:_CACHE.popitem(last=False)
    return counts


def enrich_tia_metrics(workspace,rows):
    """Mutate only supplied TIA rows with a fresh ``tia_public_counts`` mapping.

    Unsealed native-journal projections keep their explicit observed provenance.
    Missing, changed or corrupt sealed evidence replaces stale counts by unknowns.
    Cached trust requires unchanged receipt and every objects.jsonl signature.
    """
    workspace=Path(workspace).resolve()
    for row in rows:
        if not _is_tia(row):continue
        counts=_unknown()
        if row.get('sealed') is True and row.get('execution_kind')=='NATIVE':
            try:counts=_receipt_counts(workspace,row)
            except (OSError,ValueError,KeyError,TypeError,UnicodeError,AttributeError):pass
        else:
            observed=(row.get('details') or {}).get('tia_public_counts')
            if (_validated_tia_counts(observed) is not None
                    and observed.get('evidence')=='OBSERVED_NATIVE_JOURNAL'):
                counts=dict(observed)
        row['tia_public_counts']=counts
