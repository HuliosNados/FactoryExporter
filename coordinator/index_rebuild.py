"""Rebuild only a derived PRC1 search view from pinned, unchanged format packs."""
import uuid
from pathlib import Path
from .contracts import validate_request
from .files import no_links,read_json,digest,relative_posix,source_path,within
from .consumer_bridge import verify_code,CODE


def validate_source(root,seal,*,full=True):
    root=no_links(root).resolve()
    if digest(root/'CATALOG.json')!=seal:raise ValueError('CATALOG_TRUST_SEAL_MISMATCH')
    catalog=read_json(root/'CATALOG.json',32*1024*1024)
    if read_json(root/'COMMIT.json')!={'schema':catalog['schema'],'catalog_sha256':seal}:raise ValueError('CATALOG_COMMIT_MISMATCH')
    if catalog.get('production_activation') is not False:raise ValueError('CATALOG_ACTIVATION_NOT_ADMITTED')
    verify_code()
    if full:
        for prefix,pins in catalog['backend_files'].items():
            if prefix not in ('step7','tia'):raise ValueError('BACKEND_NAMESPACE')
            folder=within(root,prefix)
            # A preserved pack can contain forensic temp files. Only catalog-pinned
            # files are admitted; rebuild materializes that exact subset separately.
            for relative,row in pins.items():
                path=within(folder,relative)
                if path.stat().st_size!=row['size'] or digest(path)!=row['sha256']:raise ValueError('BACKEND_BYTES_CHANGED')
    return catalog


def source_root(workspace,source):
    path=Path(source)
    return no_links(path).resolve() if path.is_absolute() else within(workspace,source)


def rebuild_request(root,seal,asset_uuid,*,workspace=None):
    path=no_links(root).resolve()
    if workspace is not None and path.is_relative_to(Path(workspace).resolve()):
        source=path.relative_to(Path(workspace).resolve()).as_posix()
        if source=='.':raise ValueError('CONSUMER_MUST_HAVE_OWN_SUBDIRECTORY')
    else:source=str(path)
    return validate_request({'schema':'factory-job-request-v2','request_id':str(uuid.uuid4()),
        'operation':'rebuild','execution_kind':'OFFLINE','profile':'DIAGNOSTIC_CORE',
        'source':{'descriptor_id':'PRC1_VIEW','path':source,'expected_sha256':seal,
            'container_manifest_sha256':seal,'format':'CROSS_FORMAT','exact_version':'0.3.0-prc1'},
        'identity':{'asset_uuid':asset_uuid,'reviewed':True,'authoritative':True},
        'selection':[{'object_id':'view.sqlite','owner':'DERIVED_INDEX','software':'PRC1'}],'checkpoint':None})


class IndexRebuildAdapter:
    kind='OFFLINE'
    def __init__(self,workspace):self.workspace=source_path(workspace);self.cleanup_confirmed=True

    def preflight(self,request):
        try:
            if request['operation']!='rebuild':raise ValueError('REBUILD_OPERATION_REQUIRED')
            catalog=validate_source(source_root(self.workspace,request['source']['path']),request['source']['expected_sha256'],full=False)
            if request['identity']['asset_uuid'] not in {r['asset_uuid'] for r in catalog['assets']}:raise ValueError('ASSET_NOT_IN_PINNED_CATALOG')
            return {'eligible':True,'reasons':[],'native_calls':0}
        except (ValueError,OSError,KeyError) as error:return {'eligible':False,'reasons':[str(error)],'native_calls':0}

    def execute(self,request,emit,stop_requested):
        from .owned_worker import run_consumer_worker
        output=within(self.workspace,'work/indexes/r'+uuid.uuid4().hex[:8])
        output.parent.mkdir(parents=True,exist_ok=True)
        emit(completed=0,total=None,phase='OFFLINE_INDEX_REBUILD')
        payload={'operation':'rebuild','root':str(source_root(self.workspace,request['source']['path'])),'seal':request['source']['expected_sha256'],
            'base':str(CODE/'base'),'workspace':str(self.workspace),'output':str(output),'asset':request['identity']['asset_uuid']}
        self.cleanup_confirmed=False
        try:result=run_consumer_worker(payload,self.workspace,timeout=300,stop_requested=stop_requested)
        except Exception as error:
            self.cleanup_confirmed=getattr(error,'cleanup_proven',False)
            raise
        self.cleanup_confirmed=result['cleanup_proven']
        response=result['response']
        if result['exit_code']!=0 or response.get('status')!='OK':raise ValueError(response.get('error','REBUILD_FAILED'))
        proof=response['result'];files=[]
        for path in sorted(output.rglob('*')):
            if path.is_file():files.append({'path':relative_posix(path,self.workspace),'sha256':digest(path),'bytes':path.stat().st_size})
        return {'schema':'factory-offline-rebuild-result-v1','execution_kind':'OFFLINE','files':files,
            'remaining':0,'native_calls':0,'source_unchanged':True,'cleanup_proven':True,
            'release_path':relative_posix(output,self.workspace),'catalog_sha256':proof['seal'],
            'assets':proof['assets'],'objects':proof['objects'],
            'excluded_unpinned_files':proof.get('excluded_unpinned_files',[])}

    def audit(self,result,request):
        from .consumer_bridge import ConsumerBridge
        validate_source(source_root(self.workspace,request['source']['path']),request['source']['expected_sha256'])
        for row in result['files']:
            path=within(self.workspace,row['path'])
            if path.stat().st_size!=row['bytes'] or digest(path)!=row['sha256']:raise ValueError('REBUILD_RESULT_CHANGED')
        proof=ConsumerBridge(within(self.workspace,result['release_path']),CODE/'base',result['catalog_sha256']).query('verify')
        if proof['assets']!=result['assets']:raise ValueError('REBUILD_SCOPE_MISMATCH')
        return {'verified':True,'kind':'OFFLINE','native_verified':False,'catalog_sha256':result['catalog_sha256']}
