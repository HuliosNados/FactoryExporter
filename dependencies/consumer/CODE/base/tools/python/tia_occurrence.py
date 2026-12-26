"""Offline staging boundary for the accepted RC1 occurrence envelope."""
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path,PurePosixPath,PureWindowsPath
import csv,hashlib,io,json,sys,zipfile

VERSION='0.1.0-staging1'
SCHEMA='machine-pack-tia-staging-v1'
ACCEPTED_RC_SHA='4212f462251d376ea511bfa3e68f7f20d98a9b88eb142115f7a7fa997f2ecf19'
MAX_FILE=64*1024*1024
MAX_XML=8*1024*1024
MAX_OBJECTS=10000
ADAPTER_FILES=('tia_occurrence.py','tia_raw.py','tia_projection.py','staging_pack.py','staging_query.py','BuildStagingPacks.py')

def canonical(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf-8')
def stable(kind,*parts):return kind+'_'+hashlib.sha256(canonical(parts)).hexdigest()
def sha_file(path):
    with Path(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def adapter_fingerprint():
    root=Path(__file__).resolve().parent
    return hashlib.sha256(canonical({name:sha_file(root/name) for name in ADAPTER_FILES})).hexdigest()
def safe_relative(value):
    if not isinstance(value,str) or not value:raise ValueError('UNSAFE_RELATIVE_PATH')
    p=PurePosixPath(value)
    if p.is_absolute() or '..' in p.parts or ':' in value or '\\' in value or p.as_posix()!=value:raise ValueError('UNSAFE_RELATIVE_PATH')
    for part in p.parts:
        if part.rstrip(' .')!=part or any(ord(c)<32 for c in part):raise ValueError('UNSAFE_RELATIVE_PATH')
    return value
def child(root,relative):
    safe_relative(relative);root=Path(root).resolve();p=root/relative
    for candidate in (p,*p.parents):
        if candidate==root:break
        if candidate.is_symlink() or (candidate.exists() and getattr(candidate.lstat(),'st_file_attributes',0)&0x400):raise ValueError('REPARSE_PATH')
    if not p.resolve().is_relative_to(root):raise ValueError('PATH_OUTSIDE_ROOT')
    return p
def decode(raw):
    if raw.startswith((b'\xff\xfe',b'\xfe\xff')):return raw.decode('utf-16')
    return raw.decode('utf-8-sig')
def windows(value):return str(PureWindowsPath(value)).casefold()

class RCBundle:
    """An admitted immutable ZIP; bounded byte cache, no filesystem fallbacks."""
    def __init__(self,path):
        self.path=Path(path).resolve()
        if sha_file(self.path)!=ACCEPTED_RC_SHA:raise ValueError('RC_BUNDLE_NOT_ADMITTED')
        self.z=zipfile.ZipFile(self.path);manifest=json.loads(self.z.read('MANIFEST.json'))
        self.pins={p['path']:p for p in manifest['files']}
        if len(self.pins)!=len(manifest['files']) or len(self.z.namelist())!=len(self.pins)+1 or set(self.z.namelist())!=set(self.pins)|{'MANIFEST.json'}:raise ValueError('RC_FULL_MANIFEST_MEMBERSHIP')
        self.envelopes=manifest['envelopes'];self.cache=OrderedDict();self.cached=0;self.cache_peak=0;self.cache_limit=32*1024*1024
    def read(self,name):
        safe_relative(name)
        if name not in self.pins:raise ValueError('RC_UNPINNED_MEMBER:'+name)
        pin=self.pins[name]
        if pin['size_bytes']>MAX_FILE:raise ValueError('RC_MEMBER_BOUND')
        if name in self.cache:self.cache.move_to_end(name);return self.cache[name]
        data=self.z.read(name)
        if len(data)!=pin['size_bytes'] or hashlib.sha256(data).hexdigest()!=pin['sha256']:raise ValueError('RC_MEMBER_SHA')
        if len(data)<=self.cache_limit:
            while self.cached+len(data)>self.cache_limit:
                _,old=self.cache.popitem(last=False);self.cached-=len(old)
            self.cache[name]=data;self.cached+=len(data);self.cache_peak=max(self.cache_peak,self.cached)
        return data
    def evidence(self,name):return self.read('EVIDENCE/'+safe_relative(name))
    def json(self,name):return json.loads(self.read(name))
    def envelope(self,label):
        matches=[p for p in self.envelopes if self.json(p)['label']==label]
        if len(matches)!=1:raise ValueError('ENVELOPE_NOT_UNIQUE')
        return matches[0],self.json(matches[0])
    def close(self):self.z.close();self.cache.clear();self.cached=0

@dataclass(frozen=True)
class ReviewedScope:
    registry_bytes:bytes
    binding_bytes:bytes
    def records(self):
        registry=list(csv.DictReader(io.StringIO(decode(self.registry_bytes))))
        bindings=list(csv.DictReader(io.StringIO(decode(self.binding_bytes))))
        return registry,bindings
    def admit(self,asset,project,path):
        registry,bindings=self.records()
        active=[r for r in registry if r['AssetUuid']==asset and r['Status']=='ACTIVE']
        owners=[r for r in bindings if r['ProjectKey']==project and r['BindingStatus'] in ('REVIEWED','PROVEN')]
        if len(active)!=1 or len(owners)!=1 or owners[0]['AssetUuid']!=asset or windows(owners[0]['ProjectPath'])!=windows(path):raise ValueError('REVIEWED_PHYSICAL_SCOPE_NOT_PROVEN')
        return active[0],owners[0]
    @property
    def pins(self):return dict(registry=hashlib.sha256(self.registry_bytes).hexdigest(),bindings=hashlib.sha256(self.binding_bytes).hexdigest())

@dataclass(frozen=True)
class VerifiedOccurrence:
    envelope_path:str
    envelope_bytes:bytes
    seal:str
    descriptor_bytes:bytes
    api_bytes:bytes
    scope:ReviewedScope
    bundle:RCBundle
    @property
    def contract(self):
        if hashlib.sha256(self.envelope_bytes).hexdigest()!=self.seal:raise ValueError('VERIFIED_OCCURRENCE_CHANGED')
        return json.loads(self.envelope_bytes)
    @property
    def descriptor(self):return json.loads(self.descriptor_bytes)
    @property
    def apis(self):return json.loads(self.api_bytes)

def _rc_tools(bundle):
    vendor=Path(__file__).resolve().parents[2]/'kt4_rc1/tools'
    if not vendor.is_dir():raise ValueError('PINNED_RC1_VALIDATOR_NOT_INSTALLED')
    for name,pin in bundle.pins.items():
        if name.startswith('CODE/'):
            path=vendor.parent/name[5:]
            if not path.is_file() or sha_file(path)!=pin['sha256']:raise ValueError('RC1_VALIDATOR_CODE_CHANGED')
    if str(vendor) not in sys.path:sys.path.insert(0,str(vendor))

def source_fingerprint(baseline,descriptor,expected):
    if baseline.get('complete') is not True or baseline.get('errors'):raise ValueError('SOURCE_BASELINE_INCOMPLETE')
    files=[{k:f[k] for k in ('relative_path','size_bytes','mtime_ns','sha256')} for f in baseline['files']]
    actual=hashlib.sha256(json.dumps(dict(files=files,directories=baseline.get('directories',[])),ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    if actual!=expected or baseline.get('manifest_sha256')!=expected:raise ValueError('SOURCE_MANIFEST_CONTENT_MISMATCH')
    root=baseline['root']
    if windows(root)==windows(descriptor['full_path']):root=str(PureWindowsPath(root).parent)
    matches=[f for f in files if windows(str(PureWindowsPath(root)/f['relative_path']))==windows(descriptor['full_path'])]
    if len(matches)!=1 or matches[0]['sha256']!=descriptor['sha256']:raise ValueError('DESCRIPTOR_BYTES_NOT_IN_SOURCE_MANIFEST')

def validate_occurrence(envelope,bundle,scope,envelope_path):
    if envelope.get('schema')!='KT4_ACCEPTANCE_ENVELOPE_DRAFT_V2':raise ValueError('UNSUPPORTED_ENVELOPE_SCHEMA')
    if len(envelope.get('objects',[]))>MAX_OBJECTS:raise ValueError('OBJECT_BOUND')
    ids=[o['identity_key'] for o in envelope['objects']]
    if len(ids)!=len(set(ids)):raise ValueError('DUPLICATE_NATIVE_IDENTITY')
    _rc_tools(bundle)
    from tia_module_rc import verify_envelope,admit_version
    # Re-check the normative RC evidence, not an XML-count proxy for coverage.
    verify_envelope(envelope,bundle.evidence)
    selection=json.loads(bundle.evidence(envelope['descriptor_evidence']['bundle_relative_path']))
    selected=[e['descriptor'] for e in selection['entries'] if e['descriptor']['descriptor_id']==envelope['source_descriptor_id']]
    if len(selected)!=1:raise ValueError('DESCRIPTOR_NOT_UNIQUE')
    descriptor=selected[0]
    if descriptor['project_key']!=envelope['project_key'] or descriptor['sha256']!=envelope['source_descriptor_sha256']:raise ValueError('DESCRIPTOR_SCOPE_MISMATCH')
    scope.admit(envelope['asset_uuid'],envelope['project_key'],descriptor['full_path'])
    baseline=json.loads(bundle.evidence(envelope['source_baseline']['bundle_relative_path']))
    source_fingerprint(baseline,descriptor,envelope['source_container_manifest_sha256'])
    capability=bundle.json('REPORTS/TIA_MODULE_CAPABILITY_CONTRACT.json');apis=[]
    for attempt in envelope['attempts']:
        snapshot=next(s for s in envelope['attempt_source_snapshots'] if s['native_result_path']==attempt['bundle_relative_path'])
        prefix=str(PurePosixPath(snapshot['source_before']['bundle_relative_path']).parent)+'/'
        if 'EVIDENCE/'+prefix+'request.json' not in bundle.pins:
            if any(o['raw_evidence'] and o['native_evidence']['bundle_relative_path'].startswith(prefix) for o in envelope['objects']):raise ValueError('RAW_EXPORT_REQUEST_PROOF_MISSING')
            apis.append(dict(generation=None,api_id=None,dll_sha256=None,native_result=attempt['bundle_relative_path'],
                native_project_version=None,native_version_generation=None,proof_mode='AUXILIARY_INVENTORY_CONTEXT_ONLY_API_UNKNOWN_RAW_NOT_ADMITTED'))
            continue
        request=json.loads(bundle.evidence(prefix+'request.json'));meta=json.loads(bundle.evidence(prefix+'project_metadata.json'))
        generation=str(request['portal_generation'])
        admit_version(capability,generation,request['api_id'],request['engineering_dll_sha256'])
        if (request['descriptor_id']!=envelope['source_descriptor_id'] or request['descriptor_sha256']!=envelope['source_descriptor_sha256'] or
            meta['descriptor_id']!=envelope['source_descriptor_id'] or meta['opener_api_id']!=request['api_id'] or meta['copy_opened'] is not True or meta['source_opened'] is not False):raise ValueError('EXACT_OPENER_OR_COPIED_SOURCE_NOT_PROVEN')
        apis.append(dict(generation=generation,api_id=request['api_id'],dll_sha256=request['engineering_dll_sha256'],
            native_project_version=meta.get('native_project_version'),native_version_generation=meta.get('native_version_generation'),proof_mode='EXACT_REQUEST_AND_COPIED_PROJECT_METADATA'))
    qualified=[a for a in apis if a['generation'] is not None]
    if not qualified or len({(a['generation'],a['api_id'],a['dll_sha256']) for a in qualified})!=1:raise ValueError('MIXED_OR_UNPROVEN_EXPORT_API_OCCURRENCE')
    apis=qualified+[a for a in apis if a['generation'] is None]
    legacy=qualified[0]['generation']=='13'
    for o in envelope['objects']:
        if o.get('physical_component_binding_inferred') is not False:raise ValueError('PHYSICAL_BINDING_INFERENCE_FORBIDDEN')
        if not legacy and o['controller_or_hmi_id'] and o['raw_evidence'] and o['software_instance_id'] is None:raise ValueError('MODERN_RAW_WITHOUT_SOFTWARE_CONTEXT')
        for raw in o['raw_evidence']:
            data=bundle.evidence(raw['bundle_relative_path'])
            if len(data)>MAX_XML:raise ValueError('RAW_BOUND')
            if raw['bundle_relative_path'].lower().endswith('.xml') and b'<!DOCTYPE' in data.replace(b'\x00',b'').upper():raise ValueError('XML_DTD_FORBIDDEN')
    # Accepted envelope bytes are also pinned. A modified JSON may not acquire a new seal.
    original=bundle.json(envelope_path)
    if canonical(envelope)!=canonical(original):raise ValueError('ENVELOPE_NOT_PINNED_IN_ACCEPTED_BUNDLE')
    encoded=canonical(envelope)
    return VerifiedOccurrence(envelope_path,encoded,hashlib.sha256(encoded).hexdigest(),canonical(descriptor),canonical(apis),scope,bundle)
