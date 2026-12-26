"""Unified, UUID-scoped, read-only engineering interface over frozen adapters."""
import base64,difflib,json,functools
from pathlib import Path
from . import SCHEMA,VERSION
from .common import *

def operation(fn):
 """Deduplicate immutable-pin verification within one query, never across queries."""
 @functools.wraps(fn)
 def call(self,*a,**kw):
  outer=self._depth==0
  if outer:self._validated={};self._scope_checked=set();self._view_checked=False;self._trust()
  self._depth+=1
  try:
   if self.root.name.endswith('.pending'):raise ValueError('UNPUBLISHED_PACK')
   value=fn(self,*a,**kw)
   if outer:
    pins=list(self._validated);self._validated={}
    for fmt,rel in pins:self._backend_pin(fmt,rel)
    self._check_view();self._trust()
   return value
  finally:self._depth-=1
 return call

class CrossFormatConsumer:
 def __init__(self,root,seal,base,disabled=()):
  self.root=Path(root).resolve();self.base=Path(base).resolve();self.scopes={};self.c=None;self.disabled=frozenset(disabled);self._depth=0;self._validated={};self._scope_checked=set();self._view_checked=False
  if not self.disabled.issubset({'STEP7_CLASSIC','TIA_PORTAL'}):raise ValueError('UNKNOWN_ADAPTER_FLAG')
  try:
   if self.root.name.endswith('.pending'):raise ValueError('UNPUBLISHED_PACK')
   if not (self.root/'COMMIT.json').is_file():raise ValueError('UNPUBLISHED_PACK')
   if sha(self.root/'CATALOG.json')!=seal:raise ValueError('CATALOG_TRUST_SEAL_MISMATCH')
   self.catalog=load(self.root/'CATALOG.json');self.seal=seal
   if self.catalog.get('schema')!=SCHEMA:raise ValueError('SCHEMA_NOT_SUPPORTED')
   if load(self.root/'COMMIT.json')!=dict(schema=SCHEMA,catalog_sha256=seal):raise ValueError('UNCOMMITTED_CATALOG')
   # Historical code fingerprints are provenance of the producer. Compatible
   # readers validate catalog/backend bytes, without freezing source revisions.
   self.step,self.Tia,self.child,self.Reviewed=modules(self.base)
   self.index=safe(self.root,'view.sqlite')
   self._check_view();self.c=ro(self.index)
   self.assets={a['asset_uuid']:a for a in self.catalog['assets']}
   if len(self.assets)!=len(self.catalog['assets']):raise ValueError('DUPLICATE_ASSET')
  except Exception:self.close();raise
 def _trust(self):
  if sha(self.root/'CATALOG.json')!=self.seal or load(self.root/'COMMIT.json')!=dict(schema=SCHEMA,catalog_sha256=self.seal):raise ValueError('RELEASE_CHANGED')
 def _check_view(self):
  if sha(self.index)!=self.catalog['index_sha256']:raise ValueError('VIEW_INDEX_HASH_MISMATCH')
 def _backend_pin(self,fmt,rel):
  if (fmt,rel) in self._validated:return self._validated[(fmt,rel)]
  prefix='step7' if fmt=='STEP7_CLASSIC' else 'tia'
  pin=self.catalog['backend_files'][prefix].get(rel)
  if not pin:raise ValueError('UNPINNED_BACKEND_ARTIFACT')
  p=safe(self.root,prefix+'/'+rel)
  if not p.is_file() or p.stat().st_size!=pin['size'] or sha(p)!=pin['sha256']:raise ValueError('BACKEND_HASH_MISMATCH:'+rel)
  self._validated[(fmt,rel)]=p;return p
 def _asset(self,asset):
  uuid_scope(asset)
  if asset not in self.assets:raise ValueError('UNKNOWN_ASSET_UUID')
  a=self.assets[asset]
  if a['engineering_format'] in self.disabled:raise ValueError('ADAPTER_DISABLED')
  if not self._view_checked:self._check_view();self._view_checked=True
  return a
 def _scope(self,asset):
  a=self._asset(asset);fmt=a['engineering_format'];root=safe(self.root,a['root']);rid=a['revision']
  if asset in self._scope_checked:return self.scopes[asset]
  # Recheck trust-critical bytes even when an immutable connection is already open.
  for rel in [asset+'/asset.json',asset+'/revisions/'+rid+'/manifest.json',asset+'/revisions/'+rid+'/index.sqlite']:
   self._backend_pin(fmt,rel)
  for rel in ['provenance/registry.csv','provenance/bindings.csv','provenance/RC1.zip']:
   self._backend_pin('TIA_PORTAL',rel)
  if asset not in self.scopes:
   if fmt=='TIA_PORTAL':self.scopes[asset]=self.Tia(root,asset,rid)
   else:
    _,_,rev,scope=self.step.active_scope(root,asset,rid)
    reviewed=self.Reviewed((self.root/'tia/provenance/registry.csv').read_bytes(),(self.root/'tia/provenance/bindings.csv').read_bytes())
    for p in a['projects']:reviewed.admit(asset,p['project_key'],p['project_path'])
    self.scopes[asset]=(self.step.dbro(rev/'index.sqlite'),scope)
  self._scope_checked.add(asset);return self.scopes[asset]
 def _response(self,asset,items,status='PARTIAL',**extra):
  a=self.assets[asset]
  coverage={k:v for k,v in a['coverage'].items() if k!='native'}
  if 'native' in a['coverage']:
   coverage['native']=[{k:v for k,v in row.items() if k!='inventory_state'} for row in a['coverage']['native']]
   coverage['full_inventory']='RETAINED_IN_PINNED_NATIVE_EVIDENCE; NOT_INLINED_IN_EVERY_QUERY'
  return dict(query_schema=SCHEMA,consumer_version=VERSION,asset_uuid=asset,engineering_format=a['engineering_format'],status=status,complete=False,coverage=coverage,provenance=dict(catalog_sha256=self.seal,backend_revision=a['revision'],reviewed_hashes=self.catalog['reviewed_hashes']),items=items,**extra)
 @operation
 def summary(self,asset):
  a=self._asset(asset);self._scope(asset)
  families=[r[0] for r in self.c.execute('SELECT DISTINCT kind FROM objects WHERE asset_uuid=? ORDER BY kind',(asset,))]
  summary={k:v for k,v in a.items() if k not in ('coverage','occurrences')}
  summary['occurrences']=[]
  for occ in a['occurrences']:
   brief={k:v for k,v in occ.items() if k!='data_json'}
   if 'data_json' in occ:
    data=occ['data_json'];brief['source_manifest_sha256']=data['source_manifest'];brief['source_descriptor']=data['descriptor']
    brief['opener_generations']=sorted({str(api['generation']) for api in data['apis'] if api.get('generation') is not None})
   summary['occurrences'].append(brief)
  return self._response(asset,[{**summary,'available_families':families}])
 @operation
 def coverage(self,asset):
  a=self._asset(asset);self._scope(asset);items=[]
  for native in a['coverage'].get('native',[]):
   item={k:v for k,v in native.items() if k!='inventory_state'}
   state=native.get('inventory_state',{})
   item['inventory_section_sizes']={k:len(v) for k,v in state.items() if isinstance(v,(dict,list))}
   item['section_sizes_are_family_completeness']=False;items.append(item)
  return self._response(asset,items)
 @operation
 def controllers(self,asset):
  a=self._asset(asset);self._scope(asset);return self._response(asset,a['controllers'])
 def _filters(self,asset,owner=None,software=None,occurrence=None):
  a=self._asset(asset);self._scope(asset);sql='asset_uuid=?';args=[asset]
  owners={r.get('native_owner_id',r.get('component_id')) for r in a['controllers']}
  if owner is not None:
   if owner not in owners:raise ValueError('FOREIGN_OR_UNKNOWN_OWNER')
   sql+=' AND owner=?';args.append(owner)
  if software is not None:
   hit=self.c.execute('SELECT 1 FROM objects WHERE asset_uuid=? AND software=?'+(' AND owner=?' if owner else '')+' LIMIT 1',[asset,software]+([owner] if owner else [])).fetchone()
   if not hit:raise ValueError('FOREIGN_OR_UNKNOWN_SOFTWARE')
   sql+=' AND software=?';args.append(software)
  if occurrence is not None:
   if occurrence not in {r['occurrence_id'] for r in a['occurrences']}:raise ValueError('FOREIGN_OR_UNKNOWN_OCCURRENCE')
   sql+=' AND occurrence=?';args.append(occurrence)
  return sql,args
 def _raw_bytes(self,o):
  if not o['raw_id']:raise ValueError('SOURCE_NOT_AVAILABLE')
  asset=o['asset_uuid'];s=self._scope(asset)
  if o['engineering_format']=='TIA_PORTAL':return s.read_raw(o['raw_id'],o['occurrence_id'],o['owner_id'])
  c,scope=s;r=c.execute('SELECT * FROM sources WHERE source_key=?',(o['raw_id'],)).fetchone()
  if not r or r['project_key']!=o['project_key'] or r['project_key'] not in scope['project_keys']:raise ValueError('SOURCE_SCOPE_MISMATCH')
  if o['native_type']!='SOURCE':
   b=c.execute('SELECT * FROM plc_blocks WHERE block_instance_id=?',(o['native_id'],)).fetchone()
   if not b or (b['component_id'],b['program_instance_id'],b['source_key'],b['project_key'])!=(o['owner_id'],o['software_id'],o['raw_id'],o['project_key']):raise ValueError('BLOCK_OWNER_MISMATCH')
  path=self._backend_pin('STEP7_CLASSIC',r['object_locator']);data=path.read_bytes()
  if digest(data)!=r['sha256'] or len(data)!=r['bytes']:raise ValueError('RAW_HASH_MISMATCH')
  return data
 def _verified(self,o,content=False):
  # The view is sealed and generated from real validated RAW, but RAW must still exist now.
  if o['raw_id']:
   data=self._raw_bytes(o);o=dict(o,raw_sha256=digest(data),raw_bytes=len(data))
   if content:
    if o['engineering_format']=='TIA_PORTAL' and o['node_id']:
     detail=self._scope(o['asset_uuid']).read_text_evidence(o['node_id'],o['occurrence_id'],o['owner_id']);o['content']=detail
    else:
     if len(data)>8*1024*1024:raise ValueError('TEXT_BOUND')
     if o['engineering_format']=='STEP7_CLASSIC':text,enc=decode_step_bytes(data)
     else:enc='utf-16' if data.startswith((b'\xff\xfe',b'\xfe\xff')) else 'utf-8-sig';text=data.decode(enc)
     o['content']=dict(text=text,encoding=enc,text_scope='WHOLE_ORIGINAL_SOURCE',source_sha256=o['raw_sha256'])
  elif content:o=dict(o,content=None,status='PARTIAL',reason='SOURCE_NOT_AVAILABLE')
  return o
 @operation
 def get(self,asset,object_id,owner=None,occurrence=None,software=None,content=False):
  sql,args=self._filters(asset,owner,software,occurrence)
  r=self.c.execute('SELECT data FROM objects WHERE '+sql+' AND object_id=?',[*args,object_id]).fetchone()
  if not r:raise ValueError('OBJECT_OUTSIDE_SCOPE_OR_UNKNOWN')
  o=self._verified(json.loads(r[0]),content)
  return self._response(asset,[o],status=o['status'])
 @operation
 def raw(self,asset,object_id,owner=None,occurrence=None):
  o=self.get(asset,object_id,owner,occurrence)['items'][0];data=self._raw_bytes(o)
  return self._response(asset,[dict(object_id=object_id,owner_id=o['owner_id'],software_id=o['software_id'],occurrence_id=o['occurrence_id'],project_key=o['project_key'],raw_id=o['raw_id'],sha256=digest(data),size_bytes=len(data),media_type='application/xml' if o['engineering_format']=='TIA_PORTAL' else 'text/plain',base64=base64.b64encode(data).decode())],status='AVAILABLE')
 @operation
 def page(self,asset,owner=None,software=None,occurrence=None,name=None,kind=None,text=None,mode='objects',after=None,limit=25):
  if type(limit) is not int or not 1<=limit<=100:raise ValueError('PAGE_LIMIT_BOUND')
  if mode not in ('objects','blocks','hmi','gaps','search'):raise ValueError('UNKNOWN_QUERY_MODE')
  sql,args=self._filters(asset,owner,software,occurrence)
  if mode=='hmi' and self.assets[asset]['engineering_format']=='STEP7_CLASSIC':return self._response(asset,[],status='UNSUPPORTED',reason='CLASSIC_PACK_HAS_NO_VERIFIED_HMI_INDEX',next_cursor=None,index_status='PARTIAL')
  if mode=='blocks':sql+=" AND (format='STEP7_CLASSIC' AND kind!='SOURCE' OR format='TIA_PORTAL' AND json_extract(data,'$.native.is_plc_block')=1)"
  elif mode=='hmi':sql+=" AND format='TIA_PORTAL' AND kind LIKE 'Hmi.%'"
  elif mode=='gaps':sql+=" AND json_extract(data,'$.status')!='AVAILABLE'"
  for key,value in [('name',name),('kind',kind)]:
   if value is not None:
    if not isinstance(value,str) or len(value)>256:raise ValueError('QUERY_BOUND')
    sql+=' AND '+key+'=?';args.append(value)
  if text is not None:
   if not isinstance(text,str) or not 1<=len(text)<=256:raise ValueError('QUERY_BOUND')
   escaped=text.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')
   sql+=" AND (name LIKE ? ESCAPE '\\' OR text LIKE ? ESCAPE '\\')";args.extend(['%'+escaped+'%']*2)
  query_pin=digest(canonical([self.seal,asset,owner,software,occurrence,name,kind,text,mode]))
  if after:
   if not isinstance(after,str) or len(after)>4096:raise ValueError('CURSOR_BOUND')
   try:cursor=json.loads(base64.urlsafe_b64decode(after.encode()))
   except Exception:raise ValueError('INVALID_CURSOR')
   if not isinstance(cursor,dict) or cursor.get('q')!=query_pin or not isinstance(cursor.get('id'),str):raise ValueError('CURSOR_SCOPE_MISMATCH')
   sql+=' AND object_id>?';args.append(cursor['id'])
  rows=list(self.c.execute('SELECT data FROM objects WHERE '+sql+' ORDER BY object_id LIMIT ?',[*args,limit+1]))
  items=[self._verified(json.loads(r[0])) for r in rows[:limit]]
  nxt=base64.urlsafe_b64encode(canonical(dict(q=query_pin,id=items[-1]['object_id']))).decode() if len(rows)>limit else None
  return self._response(asset,items,next_cursor=nxt,index_status='PARTIAL',match_status='MATCHES' if items else 'NO_MATCH_IN_PARTIAL_INDEX')
 @operation
 def block(self,asset,name,owner=None,software=None,occurrence=None,content=False):
  r=self.page(asset,owner,software,occurrence,name=name,mode='blocks',limit=100)
  if len(r['items'])>1 or r['next_cursor']:r['status']='AMBIGUOUS';return r
  if not r['items']:r['status']='UNKNOWN';return r
  return self.get(asset,r['items'][0]['object_id'],owner,occurrence,software,content)
 @operation
 def compare(self,asset,left,right,owner=None):
  a=self.get(asset,left,owner,content=True)['items'][0];b=self.get(asset,right,owner,content=True)['items'][0]
  if not a.get('content') or not b.get('content'):return self._response(asset,[],status='UNKNOWN',reason='CONTENT_UNAVAILABLE')
  if a['engineering_format']!=b['engineering_format']:raise ValueError('CROSS_FORMAT_SEMANTIC_COMPARISON_UNSUPPORTED')
  x=a['content']['text'];y=b['content']['text']
  if len(x)+len(y)>1024*1024:raise ValueError('COMPARE_TEXT_BOUND')
  diff=list(difflib.unified_diff(x.splitlines(),y.splitlines(),fromfile=left,tofile=right,n=2))
  return self._response(asset,[dict(left=left,right=right,equal=x==y,left_sha256=a['raw_sha256'],right_sha256=b['raw_sha256'],diff=diff[:200],diff_truncated=len(diff)>200)],status='AVAILABLE')
 @operation
 def binding(self,asset,object_id,target_cpu=None):
  o=self.get(asset,object_id)['items'][0]
  if o['engineering_format']!='TIA_PORTAL' or not o['native_type'].startswith('Hmi.'):return self._response(asset,[],status='UNSUPPORTED',reason='NOT_A_VERIFIED_HMI_OBJECT')
  if target_cpu is not None:raise ValueError('HMI_PHYSICAL_CPU_BINDING_NOT_PROVEN')
  return self._response(asset,[dict(object_id=object_id,hmi_owner_id=o['owner_id'],physical_cpu_binding='UNKNOWN',symbolic_observations=o['native'])],status='UNKNOWN')
 def close(self):
  for s in self.scopes.values():
   if isinstance(s,tuple):s[0].close()
   else:s.close()
  self.scopes.clear()
  if self.c:self.c.close();self.c=None
 def __enter__(self):return self
 def __exit__(self,*a):self.close()
