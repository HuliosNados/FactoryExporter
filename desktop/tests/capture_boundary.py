"""Small, explicit protected-file audit around GUI and EXE smoke tests."""
import sys,json,hashlib
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from factory_desktop.paths import APPLICATION_ROOT as APP
from factory_desktop.adapters.bulk1 import _PINS,RELEASE_ROOT
from factory_desktop.adapters.factory import load_snapshot
root=APP.parent
paths=[root/'CF1/release12'/name for name in ('CATALOG.json','COMMIT.json','view.sqlite','tia/provenance/registry.csv','tia/provenance/bindings.csv')]
paths.append(root/'Factory_Physical_Discovery_093/PROJECTS.csv')
paths.extend(root/RELEASE_ROOT/rel for rel in _PINS)
for folder in (root/'coordinator',root/'native/KT4_TIA_LAB/tools'):
 paths.extend(folder.rglob('*.py'))
paths.extend((root/'OpennessWorkers').rglob('TiaWorker.exe'))
snapshot=load_snapshot(root)
project=next(p for p in snapshot['projects'] if p['id']=='0f2e11c430a5aa2a')
raw=next(r for r in snapshot['raws'] if r.get('project_id')==project['id'] and r.get('type')=='XML')
paths.extend([Path(project['path']),Path(raw['path'])])
current={}
for path in sorted(set(paths)):
 if path.is_file():
  with path.open('rb') as stream:digest=hashlib.file_digest(stream,'sha256').hexdigest()
  current[str(path)]={'sha256':digest,'size':path.stat().st_size}
report=APP/'reports/PROTECTED_BEFORE.json'
if '--after' in sys.argv:
 before=json.loads(report.read_text(encoding='utf-8'));changes=[p for p in before if current.get(p)!=before[p]]
 data={'result':'PASS' if not changes else 'CHANGED_DURING_PARALLEL_OBSERVATION','audited_files':len(before),'changed_paths':changes,'scope':'Explicit immutable metadata, selected original+RAW, coordinator Python sources, stable worker binaries. Live journals excluded. No claim of hashing all original projects or all RAW.'}
 (APP/'reports/PROTECTED_AUDIT.json').write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8');print(data)
else:report.write_text(json.dumps(current,ensure_ascii=False,indent=2),encoding='utf-8');print('Protected baseline:',len(current),'files')
(APP/'reports/REAL_DATA_SUMMARY.json').write_text(json.dumps(snapshot['statistics'],ensure_ascii=False,indent=2),encoding='utf-8')
