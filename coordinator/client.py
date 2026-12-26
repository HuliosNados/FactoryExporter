"""Clients publish data requests; only the coordinator writes the queue DB."""
from datetime import datetime, timezone

from .contracts import validate_request, uid
from .files import within, atomic_json, read_json
from .settings import load_settings


def _parse_utc_timestamp(value):
    """Return a one-element sort key containing the parsed UTC datetime.

    Missing or unparseable timestamps return an empty tuple. It sorts before
    any parsed time and allows the caller to fall back to another field.
    Interpret legacy timestamps without an offset as UTC.
    """
    if not isinstance(value, str):
        return ()
    text = value.strip()
    normalized = text[:-1] + '+00:00' if text.endswith(('Z', 'z')) else text
    try:
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return (parsed.astimezone(timezone.utc),)
    except (ValueError, OverflowError):
        return ()


def status_sort_key(row):
    """Return a deterministic recency key for a job status document.

    Use the first parseable time from ``details.finished_utc``, ``updated_utc``,
    and ``created_utc`` (also accepted in legacy ``details``). Equal times are
    ordered by parsed update time, parsed creation time, ``seq``, and ``job_id``.
    The key depends only on the status document.
    """
    if not isinstance(row, dict):
        return ((), (), (), 0, '')
    details = row.get('details')
    if not isinstance(details, dict):
        details = {}
    finished = _parse_utc_timestamp(details.get('finished_utc'))
    updated = _parse_utc_timestamp(row.get('updated_utc'))
    created = _parse_utc_timestamp(row.get('created_utc')) or _parse_utc_timestamp(details.get('created_utc'))
    seq_raw = row.get('seq')
    seq = seq_raw if isinstance(seq_raw, int) and not isinstance(seq_raw, bool) else 0
    return (
        finished or updated or created,
        updated,
        created,
        seq,
        str(row.get('job_id') or ''),
    )


def submit(request, workspace):
    doc=validate_request(request);settings=load_settings(workspace);root=settings.workspace
    path=within(root,'state/jobs/inbox/'+doc['request_id']+'.json')
    atomic_json(path,doc,immutable=True)
    return {'job_id':doc['request_id'],'status':'SUBMITTED','native_launched':False}


def get_status(job_id, workspace):
    uid(job_id);root=load_settings(workspace).workspace
    path=within(root,'state/jobs/status/'+job_id+'.json')
    if path.exists():return read_json(path)
    if within(root,'state/jobs/inbox/'+job_id+'.json').exists():
        return {'job_id':job_id,'state':'SUBMITTED','native_verified':False,'sealed':False}
    raise FileNotFoundError('JOB_NOT_FOUND')


def list_status(workspace, limit=200):
    """Read up to ``limit`` status documents in descending ``status_sort_key`` order."""
    root=load_settings(workspace).workspace
    folder=within(root,'state/jobs/status')
    rows=[]
    if folder.exists():
        for p in sorted(folder.glob('*.json'), key=lambda item: item.name):
            try:
                doc=read_json(p)
            except (OSError,ValueError):
                continue
            if isinstance(doc,dict):
                rows.append(doc)
    rows.sort(key=status_sort_key,reverse=True)
    return rows[:limit]


def request_stop(job_id, workspace):
    uid(job_id);root=load_settings(workspace).workspace
    get_status(job_id,root)
    atomic_json(within(root,'state/jobs/stop/'+job_id+'.json'),
        {'schema':'factory-job-stop-v1','job_id':job_id},immutable=True)
    return {'job_id':job_id,'status':'STOP_REQUESTED'}
