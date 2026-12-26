"""New-machine TIA route; qualified context is rechecked at admission and execution."""
import hashlib
import os
from pathlib import Path
from ..settings import load_settings
from ..files import read_json,digest,within,canonical
from ..native_context import load_binding,source_manifest_pin,source_manifest_matches


class TiaAdapter:
    kind='NATIVE'

    def __init__(self,workspace):self.workspace=Path(workspace).absolute();self.cleanup_confirmed=False

    def preflight(self,request):
        reasons=[];worker_pin=None
        if not load_settings(self.workspace).native_enabled:reasons.append('NATIVE_DISABLED')
        if os.name!='nt':reasons.append('WINDOWS_REQUIRED_FOR_NATIVE_ACCEPTANCE')
        if not reasons:
            try:
                binding=load_binding(self.workspace,request,require_qualification=False)
                worker_pin=binding['environment']['worker']['sha256']
            except (ValueError,OSError,KeyError,RuntimeError) as error:reasons.append(str(error))
        return {'eligible':not reasons,'reasons':reasons,'native_calls':0,'worker_sha256':worker_pin,
            'qualification':'OPTIONAL_LAB_DIAGNOSTIC','whole_project_complete':False}

    def execute(self,request,emit,stop_requested):
        verdict=self.preflight(request)
        if not verdict['eligible']:raise RuntimeError('NATIVE_ACCEPTANCE_REQUIRED:'+str(verdict['reasons']))
        from ..native_execution import execute_bound
        def progress(**details):
            if details.get('native_cleanup_proven') is True:self.cleanup_confirmed=True
            emit(**details)
        return execute_bound(request,self.workspace,progress,stop_requested)

    def audit(self,result,request):
        binding=load_binding(self.workspace,request,require_qualification=False);ctx=binding['context']
        if result.get('source_context_sha256')!=hashlib.sha256(canonical(ctx)).hexdigest():raise ValueError('NATIVE_RESULT_CONTEXT_CHANGED')
        if result.get('execution_kind')!='NATIVE' or result.get('native_calls')!=1:raise ValueError('NATIVE_RESULT_KIND')
        for row in result['files']:
            path=within(self.workspace,row['path'])
            if path.stat().st_size!=row['bytes'] or digest(path)!=row['sha256']:raise ValueError('NATIVE_RESULT_BYTES_CHANGED')
        proof_path=within(self.workspace,result['execution_proof']);proof=read_json(proof_path)
        if not(proof.get('source_unchanged') is True and proof.get('cleanup_proven') is True and
                proof.get('worker_exit')==0 and isinstance(proof.get('worker_sha256'),str) and len(proof['worker_sha256'])==64 and proof.get('qualification') is False):
            raise ValueError('NATIVE_EXECUTION_PROOF_REQUIRED')
        from ..native_execution import helpers,collect_verified
        core,guard,auditor,inspector,review=helpers();job=proof_path.parent
        before=read_json(job/'SOURCE_BEFORE.json',64*1024*1024)
        if not source_manifest_matches(before,ctx['container_manifest_sha256']) or not core.verify_source(before,ctx['kind'])['source_unchanged']:
            raise ValueError('NATIVE_SOURCE_CHANGED_AT_AUDIT')
        admitted,exports=collect_verified(job,self.workspace,request,auditor)
        if sorted(admitted)!=sorted(result['verified_objects']) or result['remaining']!=len(request['selection'])-len(admitted):
            raise ValueError('NATIVE_SELECTED_RESULT_MISMATCH')
        if any(row not in result['files'] for row in exports):raise ValueError('NATIVE_EXPORT_NOT_RECEIPTED')
        return {'verified':True,'kind':'NATIVE','native_verified':True,
            'scope':'SELECTED_EXPORTED_BYTES_HASH_XML_AND_PROVEN_NATIVE_ANCESTRY',
            'whole_project_complete':False,'windows_field_acceptance':'SOURCE_SPECIFIC_CANARY'}
