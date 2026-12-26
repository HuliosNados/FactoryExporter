"""Versioned plain dictionaries shared with the Qt layer and offline services."""
from datetime import datetime, timezone

SCHEMA_VERSION = 1


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def project_record(**values):
    record = dict(id='', name='', machine='UNKNOWN', asset_uuid='', identity_status='UNKNOWN',
                  format='', version='', path='', source_hash='', source_manifest='', container_id='',
                  status='DISCOVERED_ONLY', coverage={'complete': False, 'status': 'UNKNOWN'},
                  export_date='', last_check='', plc=[], hmi=[], owners=[], evidence=[], metadata={})
    record.update(values)
    return record


def raw_record(**values):
    record = dict(id='', project_id='', name='', owner='', device='', language='', type='', version='',
                  format='', path='', size=0, sha256='', trust='UNKNOWN', acquired='', verification='NOT_CHECKED',
                  source_hash='', source_manifest='', container_id='', occurrence_id='', asset_uuid='',
                  evidence=[], metadata={})
    record.update(values)
    return record


def empty_snapshot():
    return dict(schema_version=SCHEMA_VERSION, projects=[], raws=[], errors=[], jobs=[], sources=[],
                warnings=[], statistics={}, loaded_at=utc_now(), stale=False)
