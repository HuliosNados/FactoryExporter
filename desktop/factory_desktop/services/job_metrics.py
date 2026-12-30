"""Pure public job counters; no filesystem access or queue mutations.

Classic summaries partition inventory into exported, protected, remaining and
unavailable. Errors are an independent observation and may overlap remaining or
unavailable. Never subtract errors from unavailable or sum those columns as a
partition. A job-level SKIPPED outcome is not a count of skipped native blocks.
"""
from coordinator.progress import number, project_progress

TIA_COUNT_KEYS=('total','success','errors','skipped','remaining','unit','protected_excluded')


def _validated_tia_counts(value):
    """Accept only the explicit receipt/journal projection contract."""
    if not isinstance(value,dict) or value.get('schema')!='factory-tia-public-counts-v1':return None
    if value.get('evidence') not in ('VERIFIED_RECEIPT','OBSERVED_NATIVE_JOURNAL'):return None
    if value.get('unit')!='объектов TIA' or any(key not in value for key in TIA_COUNT_KEYS):return None
    for key in TIA_COUNT_KEYS:
        if key!='unit' and value[key] is not None and number(value[key]) is None:return None
    if value.get('evidence')=='OBSERVED_NATIVE_JOURNAL' and (value['total'] is not None or value['remaining'] is not None):return None
    if value['total'] is not None:
        if (value.get('scope')!='XML_EXPORT_ATTEMPTS' or value['remaining']!=0
                or value['success'] is None or value['errors'] is None
                or value['total']!=value['success']+value['errors']):return None
    result={key:value[key] for key in TIA_COUNT_KEYS}
    if value.get('scope')=='XML_EXPORT_ATTEMPTS':result['scope']=value['scope']
    return result


def _is_tia(status):
    details=status.get('details') or {}
    return bool(details.get('tia_native_run') or details.get('native_job_path')
                or status.get('source_format')=='TIA_PORTAL'
                or 'TIA' in str(details.get('progress_unit') or ''))


def counts_from_status(status, summary=None):
    """Return human counter values, preserving None for unobserved quantities.

    ``summary`` is the existing project_block_summary/classic_history summary:
    total/protected/exported/remaining/unavailable/errors. Its total includes
    protected blocks; unavailable already excludes them. A supplied summary
    defines the entire counter scope, so missing errors cannot be replaced by
    a recovery-attempt counter from status.

    Without a summary Classic program/recovery totals do not establish a whole
    block inventory. Keep total/skipped unknown rather than mix programs with
    blocks, or selected recovery targets with all exported blocks. TIA exported
    is an object count; operation counts never become object or XML totals.
    """
    details = status.get('details') or {}
    if _is_tia(status):
        # An explicit top-level projection also invalidates any older embedded
        # projection; never fall through to stale trusted counts after rejection.
        value=status.get('tia_public_counts') if 'tia_public_counts' in status else details.get('tia_public_counts')
        trusted=_validated_tia_counts(value)
        if trusted is not None:return trusted
        return dict(total=None,success=None,errors=None,skipped=None,remaining=None,
                    unit='объектов TIA',protected_excluded=None)
    if summary is None:
        summary = status.get('worker_block_summary')
    if summary is not None:
        total, protected, exported, remaining, unavailable, errors = (
            number(summary.get(key)) for key in
            ('total', 'protected', 'exported', 'remaining', 'unavailable', 'errors'))
        public_total = total - protected if total is not None and protected is not None and total >= protected else None
        if (None not in (total, protected, exported, remaining, unavailable)
                and total != protected + exported + remaining + unavailable):
            public_total = None
        return dict(total=public_total, success=exported, errors=errors,
                    skipped=unavailable, remaining=remaining, unit='блоков',
                    protected_excluded=protected)

    # coordinator.progress owns simulated completed/exported and invalid-total
    # semantics; feed it the same immutable snapshot without inventing defaults.
    normalized = {**status, 'job_id': status.get('job_id', ''), 'details': details}
    progress = project_progress(normalized)
    unit = progress['unit'] if isinstance(progress['unit'], str) and progress['unit'] else 'объектов'
    classic_native = bool(details.get('classic_native_job_path') or status.get('classic_engine') == 'native_reader')
    classic = bool(not classic_native and (details.get('classic_legacy_job_path') or details.get('classic_job_path')
                   or status.get('source_format') == 'STEP7_CLASSIC'
                   or 'STEP7' in unit or unit == 'блоков довыгрузки'))
    starter = bool(details.get('starter_job_path') or details.get('starter_run_path')
                   or status.get('source_format') == 'STARTER' or unit == 'приводов')
    tia = bool(not starter and (details.get('tia_native_run') or details.get('native_job_path')
               or status.get('source_format') == 'TIA_PORTAL' or 'TIA' in unit))
    total = progress['total']
    success = progress['success']
    errors = progress['errors']
    remaining = progress['remaining']
    if details.get('winccflex_counts') or status.get('source_format')=='WINCC_FLEXIBLE':
        if isinstance(details.get('remaining'),list):
            remaining = len(details['remaining'])
        elif remaining is None and total is not None and progress['processed'] is not None:
            remaining = max(0, total - progress['processed'])
        return dict(total=total,success=success,errors=errors,skipped=None,remaining=remaining,
                    unit='панелей',protected_excluded=None,**(details.get('winccflex_counts') or {}))
    if classic:
        total, unit = None, 'блоков'
    elif classic_native:
        if unit == 'объектов':
            unit = 'блоков'
        if remaining is None and total is not None and progress['processed'] is not None:
            remaining = max(0, total - progress['processed'])
    elif starter:
        if unit == 'объектов':
            unit = 'приводов'
        raw_rem = details.get('remaining')
        if isinstance(raw_rem, list):
            remaining = len(raw_rem)
        elif remaining is None and total is not None and progress['processed'] is not None:
            remaining = max(0, total - progress['processed'])
        if status.get('state') == 'SUCCEEDED' and progress['processed'] is not None:
            if total is None:
                total = progress['processed']
            if success is None:
                success = progress['processed']
            if errors is None:
                errors = 0
    elif tia:
        # Only an explicit object progress unit supports an object total.
        if unit not in ('объекты TIA', 'объектов TIA'):
            total = None
        unit = 'объектов TIA'
    elif remaining is None and total is not None and progress['processed'] is not None:
        remaining = max(0, total - progress['processed'])
    return dict(total=total, success=success, errors=errors,
                skipped=None, remaining=remaining, unit=unit,
                protected_excluded=progress['protected'])
