"""Bounded per-job diagnostics; original projects and RAW contents are excluded."""
import hashlib
import json
import os
import re
import sqlite3
import stat
from urllib.parse import quote
import tempfile
import uuid
import zipfile
from pathlib import Path
from contextlib import closing
from .contracts import STARTER_PROJECT_PROFILE, uid
from .files import within,no_links,read_json,canonical,digest,shared_read
from .client import get_status

DIAGNOSTIC_LIMIT = 4 * 1024 * 1024
STARTER_EVIDENCE_FILES = ('OWNED_CLEANUP.json', 'worker_status.json', 'worker_progress.json',
                          'OS_BEFORE.json', 'OS_AFTER.json')


def _starter_diagnostic_members(root, job_id, details, files, budget):
    """Include bounded STARTER artifacts from this exact attempt in the ZIP.

    Files are read without following links. Missing artifacts are expected on
    early failure. Unreadable/oversized evidence is listed as omitted instead
    of failing the archive, and a long log contributes only its tail.
    """
    from .starter_export import starter_run_relative

    run_relative = starter_run_relative(job_id)
    if details.get('starter_run_path', run_relative) != run_relative:
        return []
    log_name = 'logs/jobs/' + job_id + '.log'
    members = [log_name, *(run_relative + '/' + name for name in STARTER_EVIDENCE_FILES)]
    review = details.get('native_cleanup_review') or {}
    review_path = review.get('path', '')
    if re.fullmatch(re.escape(run_relative) + r'/CLEANUP_REVIEW_[0-9a-f]{32}\.json', review_path):
        members.append(review_path)
    omitted = []
    for name in members:
        try:
            path = within(root, name)
            if not stat.S_ISREG(path.lstat().st_mode):
                raise ValueError('DIAGNOSTIC_MEMBER_TYPE')
            limit = min(budget, (128 if name == log_name else 512) * 1024)
            with shared_read(path) as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError('DIAGNOSTIC_MEMBER_TYPE')
                if name == log_name:
                    stream.seek(max(0, info.st_size - limit))
                data = stream.read(limit + 1)
            if len(data) > limit or (name == review_path and hashlib.sha256(data).hexdigest() != review.get('sha256')):
                raise ValueError('DIAGNOSTIC_MEMBER_BOUND_OR_PIN')
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            omitted.append(name)
            continue
        files[name] = data
        budget -= len(data)
    return omitted


def build_diagnostic(job_id,workspace,output):
    """Write a bounded, per-job diagnostic ZIP inside the workspace."""
    uid(job_id);root=no_links(workspace).resolve();output=no_links(output)
    if not output.resolve().is_relative_to(root):raise ValueError('DIAGNOSTIC_OUTPUT_BOUNDARY')
    files={'status.json':canonical(get_status(job_id,root))}
    request=within(root,'state/jobs/inbox/'+job_id+'.json')
    request_doc={}
    if request.exists():
        request_doc=read_json(request,256*1024)
        files['request.json']=canonical(request_doc)
    db=within(root,'state/jobs/queue.sqlite')
    if db.exists():
        with closing(sqlite3.connect('file:'+quote(str(db.absolute()),safe='/:')+'?mode=ro',uri=True)) as c:
            c.row_factory=sqlite3.Row
            rows=[dict(r) for r in c.execute('SELECT seq,state,payload,timestamp FROM events WHERE job_id=? ORDER BY seq DESC LIMIT 200',(job_id,))]
        files['events.json']=canonical(list(reversed(rows)))
    status=json.loads(files['status.json']);details=status.get('details',{});ref=details.get('receipt')
    if ref:
        p=within(root,ref['path'])
        if digest(p)==ref['sha256']:files['receipt.json']=canonical(read_json(p))
    budget=DIAGNOSTIC_LIMIT-sum(len(b) for b in files.values())
    if budget<0:raise ValueError('DIAGNOSTIC_SIZE_BOUND')
    omitted=[]
    if details.get('starter_run_path') or request_doc.get('profile')==STARTER_PROJECT_PROFILE:
        omitted=_starter_diagnostic_members(root,job_id,details,files,budget)
    manifest={'schema':'factory-diagnostic-v1','job_id':job_id,'raw_contents_included':False,
        'files':[{'path':name,'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()} for name,data in files.items()]}
    if omitted:manifest['omitted_members']=omitted
    files['MANIFEST.json']=canonical(manifest)
    output.parent.mkdir(parents=True,exist_ok=True)
    if output.exists():output=output.with_name(output.stem+'_'+uuid.uuid4().hex[:8]+output.suffix)
    fd,name=tempfile.mkstemp(dir=output.parent,suffix='.zip');os.close(fd);tmp=Path(name)
    try:
        with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED) as z:
            for key,data in files.items():z.writestr(key,data)
        with zipfile.ZipFile(tmp) as z:
            if z.testzip() is not None:raise ValueError('DIAGNOSTIC_CRC')
        os.link(tmp,output)
    finally:tmp.unlink(missing_ok=True)
    return output
