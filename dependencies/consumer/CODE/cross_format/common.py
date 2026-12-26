import hashlib,json,sqlite3,sys,uuid
from pathlib import Path

def canonical(x):return json.dumps(x,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode('utf-8')
def digest(x):return hashlib.sha256(x).hexdigest()
def sha(p):
 with Path(p).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def ident(kind,*parts):return kind+'_'+digest(canonical(parts))
def dump(p,x):Path(p).write_bytes(canonical(x)+b'\n')
def load(p):
 if Path(p).stat().st_size>64*1024*1024:raise ValueError('METADATA_BOUND')
 return json.loads(Path(p).read_bytes())
def modules(base):
 path=str(Path(base).resolve()/'tools/python')
 if path not in sys.path:sys.path.insert(0,path)
 import QueryMachinePack as step
 from staging_query import StagingScope
 from tia_occurrence import child,ReviewedScope
 return step,StagingScope,child,ReviewedScope
def ro(p):
 c=sqlite3.connect(Path(p).resolve().as_uri()+'?mode=ro&immutable=1',uri=True);c.row_factory=sqlite3.Row
 c.execute('PRAGMA query_only=ON');c.execute('PRAGMA cache_size=-2048');return c
def uuid_scope(value):
 try:
  if str(uuid.UUID(value))!=value:raise ValueError()
 except (ValueError,TypeError,AttributeError):raise ValueError('UNKNOWN_ASSET_UUID')
 return value
def decode_step_bytes(data):
 """Same encoding order as frozen reader, decoded from already verified bytes."""
 if data.startswith((b'\xff\xfe',b'\xfe\xff')):return data.decode('utf-16'),'utf-16'
 for encoding in ('utf-8-sig','cp1251','cp1252'):
  try:return data.decode(encoding),encoding
  except UnicodeDecodeError:pass
 raise ValueError('SOURCE_ENCODING_UNRESOLVED')
def safe(root,rel):
 # Reuse the accepted reparse-aware path boundary; no path from query enters this API.
 from tia_occurrence import child
 return child(Path(root),rel)
