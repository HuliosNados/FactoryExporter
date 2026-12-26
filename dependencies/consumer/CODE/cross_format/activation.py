"""Staging feature flags and rollback; no production paths or schema migration."""
import os
from pathlib import Path
from .common import load,dump,sha,digest,canonical

def _publish_pointer(store,release,seal,disabled=(),expected_previous=None):
 store=Path(store).resolve();release=Path(release).resolve()
 if not release.is_relative_to(store) or release==store:raise ValueError('STAGING_RELEASE_OUTSIDE_STORE')
 if release.name.endswith('.pending') or sha(release/'CATALOG.json')!=seal or load(release/'COMMIT.json')['catalog_sha256']!=seal:raise ValueError('RELEASE_NOT_SEALED')
 from .publication import validate
 validate(release,seal)
 if not set(disabled).issubset({'STEP7_CLASSIC','TIA_PORTAL'}):raise ValueError('UNKNOWN_ADAPTER_FLAG')
 active=store/'ACTIVE.json';previous=load(active) if active.exists() else None
 if expected_previous is not None and (not previous or digest(canonical(previous))!=expected_previous):raise ValueError('POINTER_CONCURRENT_CHANGE')
 value=dict(schema='staging-activation-v1',release=release.relative_to(store).as_posix(),catalog_sha256=seal,disabled=sorted(set(disabled)),production_activation=False)
 history=store/'activation_history';history.mkdir(exist_ok=True)
 if previous:
  pin=digest(canonical(previous));record=history/(pin+'.json')
  if not record.exists():dump(record,previous)
 temp=store/'ACTIVE.next'
 if temp.exists():raise ValueError('UNFINISHED_POINTER_PUBLICATION')
 with temp.open('xb') as f:f.write(canonical(value)+b'\n');f.flush();os.fsync(f.fileno())
 temp.replace(active);return value

def rollback(store,history_sha):
 if len(history_sha)!=64 or any(c not in '0123456789abcdef' for c in history_sha):raise ValueError('INVALID_ROLLBACK_ID')
 store=Path(store).resolve();old=load(store/'activation_history'/(history_sha+'.json'))
 if digest(canonical(old))!=history_sha or old.get('production_activation') is not False:raise ValueError('ROLLBACK_RECEIPT_CHANGED')
 return publish_pointer(store,store/old['release'],old['catalog_sha256'],old['disabled'])


def publish_pointer(store,release,seal,disabled=(),expected_previous=None):
 from .publication import writer_lock
 store=Path(store).resolve()
 with writer_lock(store/"ACTIVE.json"):
  return _publish_pointer(store,release,seal,disabled,expected_previous)
