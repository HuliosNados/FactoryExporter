"""Coordinator-owned durable queue. Short SQLite transactions, bounded snapshots."""
import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from .contracts import validate_request, uid, ACTIVE, TERMINAL
from .files import canonical, within, atomic_json, read_json, source_path
from .settings import load_settings

TRANSITIONS={
    'QUEUED':{'PREPARING','CANCELLED','BLOCKED'},
    'PREPARING':{'RUNNING','BLOCKED','FAILED','INTERRUPTED','CANCELLED','QUEUED'},
    'RUNNING':{'VERIFYING','BLOCKED','FAILED','INTERRUPTED','CANCELLED','QUEUED'},
    'VERIFYING':{'SUCCEEDED','PARTIAL','FAILED','INTERRUPTED','CANCELLED'},
    'INTERRUPTED':{'QUEUED'}, 'PARTIAL':{'QUEUED'}, 'CANCELLED':{'QUEUED'},
    'FAILED':{'QUEUED'},'BLOCKED':{'QUEUED'},'SUCCEEDED':set(),
}


def now():return datetime.now(timezone.utc).isoformat()


class JobStore:
    def __init__(self,workspace,*,batch_id=None,job_id=None):
        if batch_id is not None:uid(batch_id)
        if job_id is not None:uid(job_id)
        if batch_id is not None and job_id is not None:raise ValueError("QUEUE_SCOPE_CONFLICT")
        self.batch_id=batch_id
        self.job_id=job_id
        self.pause_scope=batch_id or ('job_'+job_id if job_id else 'queue')
        self.workspace=source_path(load_settings(workspace).workspace)
        path=within(self.workspace,'state/jobs/queue.sqlite')
        path.parent.mkdir(parents=True,exist_ok=True)
        self.db=sqlite3.connect(path,timeout=5)
        self.db.row_factory=sqlite3.Row
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, request TEXT NOT NULL,
            request_sha TEXT NOT NULL, state TEXT NOT NULL, details TEXT NOT NULL,
            created TEXT NOT NULL, updated TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id TEXT NOT NULL, state TEXT NOT NULL, payload TEXT NOT NULL, timestamp TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS events_job_seq ON events(job_id,seq);
            CREATE TABLE IF NOT EXISTS batches(id TEXT PRIMARY KEY, request_sha TEXT NOT NULL, metadata TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS queue_pauses(scope TEXT PRIMARY KEY, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS classic_timeout_reviews(batch_id TEXT PRIMARY KEY, seq INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS json_projections(kind TEXT NOT NULL, id TEXT NOT NULL,
            PRIMARY KEY(kind, id));
        ''')
        # Enqueue projections from older coordinators once, including any
        # status that was committed before its JSON file could be written.
        if self.db.execute('PRAGMA user_version').fetchone()[0] == 0:
            with self.db:
                self.db.execute('BEGIN IMMEDIATE')
                if self.db.execute('PRAGMA user_version').fetchone()[0] == 0:
                    self.db.execute("INSERT OR IGNORE INTO json_projections SELECT 'batch',id FROM batches")
                    self.db.execute("INSERT OR IGNORE INTO json_projections SELECT 'status',id FROM jobs")
                    self.db.execute('PRAGMA user_version=1')

    def __enter__(self):return self
    def __exit__(self,*args):self.db.close()

    def accept(self,document):
        return self.accept_many([validate_request(document)])[0]

    def accept_many(self,documents,batch=None,*,queue_roots=None):
        docs=[validate_request(doc) for doc in documents];stamp=now()
        if queue_roots is not None:
            from .managed_queue import ensure_schema
            ensure_schema(self)
        already_accepted=False
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            if queue_roots is not None:
                from .managed_queue import insert_entries
                docs=insert_entries(self.db,docs,queue_roots)
            if batch:
                from .batches import batch_metadata
                pin=hashlib.sha256(canonical(batch)).hexdigest();prior=self.db.execute('SELECT request_sha FROM batches WHERE id=?',(batch['batch_id'],)).fetchone()
                if prior:
                    if prior['request_sha']!=pin:raise ValueError('BATCH_ID_CONFLICT')
                    already_accepted=True
                else:
                    self.db.execute('INSERT INTO batches VALUES(?,?,?)',(batch['batch_id'],pin,canonical(batch_metadata(batch)).decode()))
                    self._queue_projection('batch',batch['batch_id'])
            for doc in ([] if already_accepted else docs):
                identifier=doc['request_id'];data=canonical(doc).decode();pin=hashlib.sha256(data.encode()).hexdigest()
                existing=self.db.execute('SELECT request_sha FROM jobs WHERE id=?',(identifier,)).fetchone()
                if existing:
                    if existing['request_sha']!=pin:raise ValueError('REQUEST_ID_CONFLICT')
                else:
                    self.db.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?,?)',(identifier,data,pin,'QUEUED','{}',stamp,stamp))
                    self.db.execute('INSERT INTO events(job_id,state,payload,timestamp) VALUES(?,?,?,?)',(identifier,'QUEUED','{}',stamp))
                    self._queue_projection('status',identifier)
        self.replay_projections()
        return [] if already_accepted else [self.status(doc['request_id']) for doc in docs]

    def accept_batch(self,document):
        from .batches import validate_batch
        batch=validate_batch(document)
        return self.accept_many(batch['requests'],batch)

    def request(self,identifier):
        uid(identifier)
        row=self.db.execute('SELECT request FROM jobs WHERE id=?',(identifier,)).fetchone()
        if not row:raise FileNotFoundError('JOB_NOT_FOUND')
        return json.loads(row['request'])

    def status(self,identifier):
        uid(identifier)
        # Fetch state and revision in one SQLite snapshot. Two SELECTs can pair
        # an old state with a newer event revision during concurrent progress.
        row=self.db.execute('''SELECT jobs.*,
            (SELECT MAX(seq) FROM events WHERE job_id=jobs.id) AS seq
            FROM jobs WHERE id=?''',(identifier,)).fetchone()
        if not row:raise FileNotFoundError('JOB_NOT_FOUND')
        doc=json.loads(row['request']);details=json.loads(row['details'])
        seq=row['seq']
        return {'schema':'factory-job-status-v2','job_id':identifier,'state':row['state'],
            'execution_kind':doc['execution_kind'],'native_verified':bool(doc['execution_kind']=='NATIVE' and details.get('sealed') and details.get('native_verified')),
            'sealed':bool(details.get('sealed')),'whole_project_complete':False,
            'cleanup_proven':details.get('cleanup_proven',False),
            'backup_status':details.get('backup_status','NOT_CONFIGURED'),
            'updated_utc':row['updated'],'seq':seq,'details':details}

    def _queue_projection(self,kind,identifier):
        self.db.execute('INSERT OR IGNORE INTO json_projections VALUES(?,?)',(kind,identifier))

    def _write_projection(self,kind,identifier,value):
        folder={'batch':'batches','status':'status','pause':'pauses'}[kind]
        try:
            atomic_json(within(self.workspace,f'state/jobs/{folder}/{identifier}.json'),
                        value,immutable=kind=='batch')
        except OSError:
            # SQLite committed the state and the retry entry together.
            return False
        return True

    def replay_projections(self):
        from .lock import ExecutionLock,Busy
        guard=ExecutionLock(self.workspace)
        guard.path=within(self.workspace,'state/jobs/projection.lock')
        try:
            with guard:
                entries=self.db.execute('SELECT kind,id FROM json_projections ORDER BY kind,id').fetchall()
                for kind,identifier in entries:
                    # Bound retries while repairing an update that raced this
                    # write. Exhaustion retains the durable pending marker.
                    for _ in range(4):
                        if kind=='batch':
                            metadata=self.db.execute('SELECT metadata FROM batches WHERE id=?',(identifier,)).fetchone()
                            value=json.loads(metadata['metadata'])
                        elif kind=='pause':
                            value=self.queue_pause(identifier)
                        else:
                            value=self.status(identifier)
                        if not self._write_projection(kind,identifier,value):break
                        if self._ack_projection(kind,identifier,value):break
        except Busy:
            # The owner rereads under this separate OS lock. Never erase its
            # pending work or contend with the lock guarding native execution.
            return

    def _ack_projection(self,kind,identifier,value):
        """Delete pending work only if the just-written revision is current."""
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            if kind=='status':
                changed=self.db.execute('''DELETE FROM json_projections WHERE kind=? AND id=?
                    AND ?=COALESCE((SELECT MAX(seq) FROM events WHERE job_id=?),0)''',
                    (kind,identifier,value['seq'] or 0,identifier)).rowcount
            elif kind=='pause':
                payload=canonical(value).decode() if value is not None else None
                changed=self.db.execute('''DELETE FROM json_projections WHERE kind=? AND id=?
                    AND ((? IS NULL AND NOT EXISTS(SELECT 1 FROM queue_pauses WHERE scope=?))
                         OR ?=(SELECT payload FROM queue_pauses WHERE scope=?))''',
                    (kind,identifier,payload,identifier,payload,identifier)).rowcount
            else:
                changed=self.db.execute('DELETE FROM json_projections WHERE kind=? AND id=?',
                                        (kind,identifier)).rowcount
        return bool(changed)

    def publish(self,identifier):
        with self.db:
            self._queue_projection('status',identifier)
        self.replay_projections()
        return self.status(identifier)

    def queue_pause(self,scope=None):
        row=self.db.execute('SELECT payload FROM queue_pauses WHERE scope=?',(scope or self.pause_scope,)).fetchone()
        return json.loads(row['payload']) if row else None

    def pause_queue(self,identifier,reason,*,detail=None,blocker_job_ids=(),auto_retry=True):
        prior=self.queue_pause()
        attempts=prior['attempts']+1 if prior and (prior['job_id'],prior['reason'])==(identifier,reason) else 1
        stamp=datetime.now(timezone.utc)
        delay=min(60,5*2**min(attempts-1,4))
        value={'job_id':identifier,'reason':reason,'detail':detail,'blocker_job_ids':list(blocker_job_ids),
               'attempts':attempts,'checked_utc':stamp.isoformat(),
               'retry_utc':(stamp+timedelta(seconds=delay)).isoformat() if auto_retry else None}
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO queue_pauses VALUES(?,?)',(self.pause_scope,canonical(value).decode()))
            self._queue_projection('pause',self.pause_scope)
        self.replay_projections()
        return value

    def clear_queue_pause(self):
        if self.queue_pause() is None:
            return
        with self.db:
            self.db.execute('DELETE FROM queue_pauses WHERE scope=?',(self.pause_scope,))
            self._queue_projection('pause',self.pause_scope)
        self.replay_projections()

    def acknowledged_classic_timeout_seq(self,batch_id):
        row=self.db.execute('SELECT seq FROM classic_timeout_reviews WHERE batch_id=?',(batch_id,)).fetchone()
        return row['seq'] if row else 0

    def acknowledge_classic_timeouts(self,batch_id):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO classic_timeout_reviews SELECT ?,COALESCE(MAX(seq),0) FROM events',
                            (batch_id,))

    def transition(self,identifier,state,**details):
        old=self.status(identifier)
        if state not in TRANSITIONS.get(old['state'],set()):raise ValueError('INVALID_STATE_TRANSITION')
        stamp=now()
        if state in TERMINAL and not details.get('finished_utc'):details['finished_utc']=stamp
        merged={**old['details'],**details}
        with self.db:
            changed=self.db.execute('UPDATE jobs SET state=?, details=?, updated=? WHERE id=? AND state=?',
                (state,canonical(merged).decode(),stamp,identifier,old['state'])).rowcount
            if changed!=1:raise ValueError('STATE_CHANGED_CONCURRENTLY')
            self.db.execute('INSERT INTO events(job_id,state,payload,timestamp) VALUES(?,?,?,?)',
                (identifier,state,canonical(details).decode(),stamp))
            self._queue_projection('status',identifier)
        return self.publish(identifier)

    def progress(self,identifier,**details):
        old=self.status(identifier);merged={**old['details'],**details};stamp=now()
        with self.db:
            self.db.execute('UPDATE jobs SET details=?,updated=? WHERE id=?',
                (canonical(merged).decode(),stamp,identifier))
            self.db.execute('INSERT INTO events(job_id,state,payload,timestamp) VALUES(?,?,?,?)',
                (identifier,old['state'],canonical(details).decode(),stamp))
            self._queue_projection('status',identifier)
        return self.publish(identifier)

    def list_jobs(self,limit=200):
        return [self.status(r['id']) for r in self.db.execute('SELECT id FROM jobs ORDER BY created DESC LIMIT ?',(limit,))]

    def next_job(self):
        if self.job_id is not None:
            row=self.db.execute("SELECT id FROM jobs WHERE state='QUEUED' AND id=?",(self.job_id,)).fetchone()
        elif self.batch_id is None:
            row=self.db.execute("SELECT id FROM jobs WHERE state='QUEUED' ORDER BY created,rowid LIMIT 1").fetchone()
        else:
            batch=self.db.execute('SELECT metadata FROM batches WHERE id=?',(self.batch_id,)).fetchone()
            if batch is None:return None
            ids=[r['job_id'] for r in json.loads(batch['metadata'])['jobs']]
            params=','.join('?' for _ in ids)
            row=self.db.execute(f"SELECT id FROM jobs WHERE state='QUEUED' AND id IN ({params}) ORDER BY created,rowid LIMIT 1",ids).fetchone()
        return row['id'] if row else None

    def events(self,identifier,after=0,limit=200):
        return [dict(r) for r in self.db.execute('SELECT seq,state,payload,timestamp FROM events WHERE job_id=? AND seq>? ORDER BY seq LIMIT ?',
            (identifier,after,limit))]

    def native_recovery_required(self):
        return bool(self.native_recovery_blockers())

    def native_recovery_blockers(self):
        return [r for r in self.list_jobs(100000)
                if r['execution_kind']=='NATIVE' and (r['state'] in ('INTERRUPTED','CANCELLED') or
                    r['details'].get('native_launch_attempted')) and not r['cleanup_proven']]

    def resume(self,identifier):
        status=self.status(identifier)
        if status['state']=='BLOCKED':raise ValueError('INVALID_STATE_TRANSITION')
        if status['execution_kind']=='NATIVE':raise ValueError('NATIVE_RECOVERY_REQUIRES_FIELD_ACCEPTANCE')
        if not status['cleanup_proven']:raise ValueError('RESUME_CLEANUP_NOT_PROVEN')
        if status['state']=='FAILED' and status['details'].get('recoverable') is not True:
            raise ValueError('FAILED_NOT_RECOVERABLE')
        stop=within(self.workspace,'state/jobs/stop/'+identifier+'.json')
        stop.unlink(missing_ok=True)
        return self.transition(identifier,'QUEUED',sealed=False,error=None,recoverable=False,
            previous_receipt=status['details'].get('receipt'),receipt=None,
            previous_backup_receipt=status['details'].get('backup_receipt'),backup_receipt=None,
            backup_for_receipt_sha256=None,backup_status='NOT_CONFIGURED',backup_error=None)
