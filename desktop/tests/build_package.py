"""Package only the independent app, never external factory inputs or own caches."""
from pathlib import Path
import hashlib,json,zipfile,sys
ROOT=Path(__file__).resolve().parents[1]
ARCHIVE=ROOT/'FACTORY_EXPORTER_DESKTOP_PORTABLE_20261102.zip'
FOLDERS=('factory_desktop','docs','tests','screenshots','reports','examples','licenses','FactoryExporterDesktop')
files=[]
for file in ROOT.iterdir():
 if file.is_file() and file.suffix.lower() in ('.md','.py','.pyw','.cmd','.ps1','.txt'):
  files.append(file)
for folder in FOLDERS:
 for file in (ROOT/folder).rglob('*'):
  if file.is_file() and '__pycache__' not in file.parts and not file.name.startswith('FAILED'):
   files.append(file)
files=sorted(set(files))
entries=[]
for path in files:
 with path.open('rb') as stream:digest=hashlib.file_digest(stream,'sha256').hexdigest()
 entries.append({'path':path.relative_to(ROOT).as_posix(),'size':path.stat().st_size,'sha256':digest})
manifest={'schema':'factory-desktop-package-v1','excludes':['original projects','external RAW/CAS','external indices','.venv','storage/cache/temp/build/jobs'], 'files':entries}
manifest_path=ROOT/'PACKAGE_MANIFEST.json';manifest_path.write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
with zipfile.ZipFile(ARCHIVE,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as archive:
 for path in files+[manifest_path]:archive.write(path,'FACTORY_EXPORTER_DESKTOP/'+path.relative_to(ROOT).as_posix())
with zipfile.ZipFile(ARCHIVE) as archive:
 bad=archive.testzip()
 if bad:raise ValueError('CRC failure: '+bad)
 for row in entries:
  data=archive.read('FACTORY_EXPORTER_DESKTOP/'+row['path'])
  if len(data)!=row['size'] or hashlib.sha256(data).hexdigest()!=row['sha256']:raise ValueError('Member SHA failure: '+row['path'])
 names=archive.namelist()
 if any('/.venv/' in name or '/storage/' in name for name in names):raise ValueError('Private working data unexpectedly packaged')
with ARCHIVE.open('rb') as stream:digest=hashlib.file_digest(stream,'sha256').hexdigest()
receipt={'result':'PASS','archive':str(ARCHIVE),'sha256':digest,'size_bytes':ARCHIVE.stat().st_size,'zip_members':len(names),'verified_sha_members':len(entries),'crc':'PASS','all_manifest_members':'PASS','manifest_self_hash':'Not self-referential; manifest entry CRC is verified and external ZIP SHA covers it.','factory_data_included':False,'native_dispatch_enabled':False,'exe':'FactoryExporterDesktop/FactoryExporterDesktop.exe','requires_internal_runtime_folder':True,'original_data_location':'Sibling accepted Exporter_Folder sources remain external.'}
(ROOT/'PACKAGE_RECEIPT.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps(receipt,ensure_ascii=False,indent=2))
