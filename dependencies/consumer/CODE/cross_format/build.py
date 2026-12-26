"""Deterministic additive search projection over pinned, unchanged format packs.

Publication is a same-volume rename after all inputs and the view are sealed.
An interrupted .pending directory is never readable. Resume revalidates inputs
and rebuilds its disposable view, retaining the original interruption journal.
"""
import os,shutil,sqlite3,time
from pathlib import Path
from . import SCHEMA,VERSION
from .common import *

def inventory(root):return {p.relative_to(root).as_posix():dict(sha256=sha(p),size=p.stat().st_size) for p in sorted(Path(root).rglob('*')) if p.is_file()}
def validate_windows_paths(output,pending,source_pins):
 if os.name!='nt':return
 for directory in [Path(output),Path(pending)]:
  for prefix,files in source_pins.items():
   for relative in files:
    path=directory/prefix/relative
    if len(str(path).encode('utf-16-le'))//2>259:raise ValueError('WINDOWS_PATH_BOUND: use a shorter workspace/release name; system settings are unchanged')
def row_object(fmt,asset,native,owner,program,occ,project,name,kind,ref=None,node=None,number=None,language=None,status='PARTIAL',payload=None,text=''):
 return dict(object_id=ident('obj',fmt,asset,native),asset_uuid=asset,engineering_format=fmt,native_id=native,owner_id=owner,software_id=program,occurrence_id=occ,project_key=project,name=name,native_type=kind,raw_id=ref,node_id=node,number=number,language=language,status=status,physical_cpu_binding='UNKNOWN',native=payload or {},text=text)
def add(c,o):
 # Text is a bounded auxiliary search projection; authoritative native data remains in its own pack.
 text=o.pop('text');c.execute('INSERT INTO objects VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(o['object_id'],o['asset_uuid'],o['engineering_format'],o['owner_id'],o['software_id'],o['occurrence_id'],o['project_key'],o['name'],o['native_type'],str(o['number']) if o['number'] is not None else None,o['raw_id'],text,canonical(o).decode()))
def project_step(c,root,asset,step,reviewed):
 a,rid,rev,scope=step.active_scope(root,asset)
 m=load(rev/'manifest.json')
 if m.get('schema_version')!=4:raise ValueError('STEP7_SCHEMA_NOT_ADMITTED')
 db=step.dbro(rev/'index.sqlite');owners={};blocks=0
 try:
  projects=[step.record(r) for r in db.execute('SELECT * FROM projects ORDER BY project_key')]
  for p in projects:reviewed.admit(asset,p['project_key'],p['project_path'])
  for r in db.execute('SELECT * FROM plc_blocks ORDER BY block_instance_id'):
   b=step.record(r);s=db.execute('SELECT * FROM sources WHERE source_key=?',(b['source_key'],)).fetchone()
   if not s:status='PARTIAL'
   else:
    if s['project_key']!=b['project_key'] or s['sha256']!=b['source_sha256']:raise ValueError('STEP7_SOURCE_OWNER_MISMATCH')
    status='AVAILABLE' if b['source_state']=='SOURCE_VALID' else 'PARTIAL'
    owners.setdefault(b['source_key'],set()).add((b['component_id'],b['program_instance_id']))
   add(c,row_object('STEP7_CLASSIC',asset,b['block_instance_id'],b['component_id'],b['program_instance_id'],b['project_key'],b['project_key'],b['block'],b['block_type'],b['source_key'],number=b['block_number'],language=b.get('language'),status=status,payload=b))
   blocks+=1
  for r in db.execute('SELECT * FROM sources ORDER BY source_key'):
   s=dict(r);p=safe(root,s['object_locator'])
   if not p.is_file() or sha(p)!=s['sha256'] or p.stat().st_size!=s['bytes']:raise ValueError('STEP7_RAW_CORRUPT')
   if s['bytes']>8*1024*1024:raise ValueError('SEARCH_SOURCE_BOUND')
   data=p.read_bytes()
   if digest(data)!=s['sha256'] or len(data)!=s['bytes']:raise ValueError('STEP7_RAW_CORRUPT')
   text,encoding=decode_step_bytes(data);own=owners.get(s['source_key'],set());owner,program=next(iter(own)) if len(own)==1 else (None,None)
   add(c,row_object('STEP7_CLASSIC',asset,'source:'+s['source_key'],owner,program,s['project_key'],s['project_key'],s['relative_path'],'SOURCE',s['source_key'],status='AVAILABLE',payload=dict(source_sha256=s['sha256'],encoding=encoding),text=text))
  components=[step.record(r) for r in db.execute('SELECT * FROM components ORDER BY component_id')]
  programs=[step.record(r) for r in db.execute('SELECT * FROM plc_programs ORDER BY program_instance_id')]
  return dict(asset_uuid=asset,engineering_format='STEP7_CLASSIC',root='step7',revision=rid,canonical_name=a['canonical_name'],aliases=a.get('aliases',[]),projects=projects,occurrences=[dict(occurrence_id=p['project_key'],project_key=p['project_key'],source_status=p['source_status']) for p in projects],controllers=components,software_instances=programs,known_sources=db.execute('SELECT COUNT(*) FROM sources').fetchone()[0],block_count=blocks,coverage=dict(status='PARTIAL',complete=False,gaps=a.get('known_gaps',[]),scope='ACCEPTED_CANONICAL_EXPORT_NOT_ALL_ENGINEERING_API'))
 finally:db.close()
def project_tia(c,root,asset,Scope):
 from tia_raw import xml_nodes
 with Scope(root,asset) as s:
  a=load(root/asset/'asset.json');raw_nodes={}
  # Parse each RAW once, compare every projected XML field against actual bytes.
  for ref,(oid,occ,project,owner,program,origin) in sorted(s.expected_refs.items()):
   data=s.read_raw(ref);nodes=xml_nodes(data);raw_nodes[ref]={canonical(n['selector']):n for n in nodes}
   add(c,row_object('TIA_PORTAL',asset,'source:'+ref,owner,program,occ,project,origin['bundle_relative_path'],'SOURCE',ref,status='AVAILABLE',payload=dict(source_sha256=origin['sha256'],media_type='application/xml'),text=data.decode('utf-16') if data.startswith((b'\xff\xfe',b'\xfe\xff')) else data.decode('utf-8-sig')))
  for oid,(occ,project,o) in sorted(s.expected_objects.items()):
   refs=sorted(k for k,v in s.expected_refs.items() if v[0]==oid)
   add(c,row_object('TIA_PORTAL',asset,oid,o['controller_or_hmi_id'],o['software_instance_id'],occ,project,o['name'],o['native_type'],refs[0] if refs else None,status='PARTIAL' if not refs else 'AVAILABLE',payload=dict(native_identity=o['identity_key'],native_owner_path=o['native_owner_path'],native_payload=o['native_payload'])))
  block_nodes={r['node_id']:dict(r) for r in s.c.execute('SELECT * FROM plc_blocks')}
  for r in s.c.execute('SELECT * FROM xml_nodes ORDER BY node_id'):
   node=raw_nodes[r['ref_id']][canonical(__import__('json').loads(r['selector_json']))];stored=__import__('json').loads(r['data_json'])
   if any(stored.get(k)!=v for k,v in node.items()):raise ValueError('PROJECTION_XML_DIFFERS_FROM_RAW')
   oid,occ,project,owner,program,origin=s.expected_refs[r['ref_id']];b=block_nodes.get(r['node_id'])
   if b and (b['name'],b['number'],b['language'],b['block_type'])!=(node['name'],node['number'],node['language'],node['block_type'] or node['xml_type']):raise ValueError('PROJECTION_PLC_HEADER_MISMATCH')
   add(c,row_object('TIA_PORTAL',asset,r['node_id'],owner,program,occ,project,node['name'],node['xml_type'],r['ref_id'],r['node_id'],node['number'],node['language'],payload=dict(node=node,is_plc_block=bool(b)),text=canonical(node['fields']).decode()))
  controllers=[dict(r) for r in s.c.execute('SELECT * FROM components ORDER BY component_id')]
  programs=[dict(r) for r in s.c.execute('SELECT * FROM plc_programs ORDER BY program_instance_id')]
  projects=[dict(r) for r in s.c.execute('SELECT * FROM projects ORDER BY project_key')]
  occurrences=[dict(r) for r in s.c.execute('SELECT * FROM occurrences ORDER BY occurrence_id')]
  for p in occurrences:p['data_json']=__import__('json').loads(p['data_json'])
  coverage=[__import__('json').loads(r[0]) for r in s.c.execute('SELECT data_json FROM collection_coverage ORDER BY occurrence_id')]
  return dict(asset_uuid=asset,engineering_format='TIA_PORTAL',root='tia',revision=s.rid,canonical_name=a['canonical_name'],aliases=a.get('aliases',[]),projects=projects,occurrences=occurrences,controllers=controllers,software_instances=programs,known_sources=len(s.expected_refs),block_count=len(block_nodes),coverage=dict(status='PARTIAL',complete=False,gaps=['HMI_PHYSICAL_CPU_UNKNOWN','RC1_FAMILY_LIMITATIONS'],native=coverage))

def _build(workspace,output,base,step_root,tia_root,input_pins,interrupt=None,resume=False):
 workspace=Path(workspace).resolve();output=Path(output).resolve();base=Path(base).resolve()
 if not output.is_relative_to(workspace) or output==workspace or output.exists():raise ValueError('FRESH_DISPOSABLE_OUTPUT_REQUIRED')
 pending=output.with_name(output.name+'.pending');start=time.perf_counter()
 step,Scope,child,Reviewed=modules(base)
 source_pins=dict(step7=inventory(step_root),tia=inventory(tia_root));source_seal=digest(canonical(source_pins))
 validate_windows_paths(output,pending,source_pins)
 if pending.exists():
  if not resume:raise ValueError('INTERRUPTED_STAGE_REQUIRES_RESUME')
  if load(pending/'JOURNAL.json')['source_seal']!=source_seal:raise ValueError('RESUME_INPUT_CHANGED')
  failed=workspace/'failures'/output.name/str(time.time_ns());failed.mkdir(parents=True)
  # Do not trust or reuse partially written SQLite. Preserve bytes and reconstruct.
  for name in ['view.sqlite','CATALOG.json','COMMIT.json']:
   p=pending/name
   if p.exists():p.rename(failed/name)
 else:
  pending.mkdir(parents=True);dump(pending/'JOURNAL.json',dict(source_seal=source_seal,state='WRITING',schema=SCHEMA))
  shutil.copytree(step_root,pending/'step7');shutil.copytree(tia_root,pending/'tia')
 if inventory(pending/'step7')!=source_pins['step7'] or inventory(pending/'tia')!=source_pins['tia']:raise ValueError('COPIED_INPUTS_DIFFER')
 if interrupt=='copied':raise InterruptedError('INTERRUPT_AFTER_COPY')
 reviewed=Reviewed((pending/'tia/provenance/registry.csv').read_bytes(),(pending/'tia/provenance/bindings.csv').read_bytes())
 c=sqlite3.connect(pending/'view.sqlite')
 try:
  c.executescript('PRAGMA page_size=4096; CREATE TABLE objects(object_id TEXT PRIMARY KEY,asset_uuid TEXT,format TEXT,owner TEXT,software TEXT,occurrence TEXT,project TEXT,name TEXT,kind TEXT,number TEXT,raw_id TEXT,text TEXT,data TEXT);')
  assets=[]
  for fmt,root in [('STEP7_CLASSIC',pending/'step7'),('TIA_PORTAL',pending/'tia')]:
   for p in sorted(root.glob('*/asset.json')):
    asset=uuid_scope(p.parent.name);assets.append(project_step(c,root,asset,step,reviewed) if fmt=='STEP7_CLASSIC' else project_tia(c,root,asset,Scope));c.commit()
  c.executescript('CREATE INDEX scope ON objects(asset_uuid,owner,occurrence,object_id); CREATE INDEX names ON objects(asset_uuid,name);')
  if c.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('VIEW_INTEGRITY')
  c.commit()
 finally:c.close()
 if interrupt=='indexed':raise InterruptedError('INTERRUPT_AFTER_INDEX')
 catalog=dict(schema=SCHEMA,consumer_version=VERSION,production_activation=False,index_sha256=sha(pending/'view.sqlite'),backend_files=source_pins,inputs=input_pins,assets=assets,reviewed_hashes=reviewed.pins,search_complete=False,code_sha256={p.relative_to(Path(__file__).parent).as_posix():sha(p) for p in sorted(Path(__file__).parent.rglob('*.py'))},frozen_adapter_sha256=inventory(base))
 dump(pending/'CATALOG.json',catalog);seal=sha(pending/'CATALOG.json')
 dump(pending/'COMMIT.json',dict(schema=SCHEMA,catalog_sha256=seal));dump(pending/'JOURNAL.json',dict(source_seal=source_seal,state='SEALED',schema=SCHEMA))
 if interrupt=='sealed':raise InterruptedError('INTERRUPT_BEFORE_PUBLICATION')
 # fsync all publication metadata before atomic rename; original packs stay untouched.
 for name in ('view.sqlite','CATALOG.json','COMMIT.json'):
  # Windows FlushFileBuffers requires a writable handle, even after writing ended.
  with (pending/name).open('r+b') as f:os.fsync(f.fileno())
 from .publication import publish
 publish(pending,output,seal)
 return dict(status='PASS',seal=seal,seconds=time.perf_counter()-start,assets=len(assets),objects=sqlite_count(output/'view.sqlite'),index_bytes=(output/'view.sqlite').stat().st_size)
def sqlite_count(p):
 c=ro(p)
 try:return c.execute('SELECT COUNT(*) FROM objects').fetchone()[0]
 finally:c.close()


def build(workspace,output,base,step_root,tia_root,input_pins,interrupt=None,resume=False):
 from .publication import writer_lock
 workspace=Path(workspace).resolve();output=Path(output).resolve()
 if not output.is_relative_to(workspace) or output==workspace:raise ValueError("FRESH_DISPOSABLE_OUTPUT_REQUIRED")
 with writer_lock(output):return _build(workspace,output,base,step_root,tia_root,input_pins,interrupt,resume)
