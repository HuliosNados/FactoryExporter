"""Retired Classic copy route. Keep its audit for historical results."""
import os
from pathlib import Path
from ..files import within,read_json,digest,atomic_json,relative_posix,source_path


class ClassicAdapter:
    kind='NATIVE'
    def __init__(self,workspace):self.workspace=source_path(workspace);self.cleanup_confirmed=True

    def preflight(self,request):
        return {'eligible':False,'reasons':['CLASSIC_COM_SELECTION_REQUIRED'],'native_calls':0}

    def execute(self,request,emit,stop_requested):
        raise RuntimeError('CLASSIC_COM_SELECTION_REQUIRED')

    def audit(self,result,request):
        from ..classic_execution import verify_export,bridge_pin
        from ..native_execution import helpers
        if os.name!='nt' or result.get('schema')!='factory-classic-result-v1':raise ValueError('CLASSIC_NATIVE_RESULT_REQUIRED')
        for row in result['files']:
            path=within(self.workspace,row['path'])
            if path.stat().st_size!=row['bytes'] or digest(path)!=row['sha256']:raise ValueError('CLASSIC_RESULT_CHANGED')
        job=within(self.workspace,result['job_path']);proof=read_json(job/'EXECUTION_PROOF.json')
        context=read_json(job/'CONTEXT.json',64*1024*1024)
        if not proof['cleanup_proven'] or not helpers()[0].verify_source(context['source_manifest'],'PROJECT')['source_unchanged']:raise ValueError('CLASSIC_SOURCE_OR_CLEANUP_CHANGED')
        counts=verify_export(job/'export',request,proof['run_id'],proof['run_started_utc'],proof['copy_path'])
        if any(result[k]!=counts[k] for k in ('exported','protected','missing','processed','remaining')):raise ValueError('CLASSIC_RESULT_COUNTS_CHANGED')
        profile_path=within(self.workspace,'config/classic/readiness.json');profile=read_json(profile_path)
        if counts['exported']>0:
            profile['native_canary']={'path':relative_posix(job/'EXECUTION_PROOF.json',self.workspace),'sha256':digest(job/'EXECUTION_PROOF.json')}
            profile['native_export_qualified']=True;profile['native_canary_still_required']=False
            atomic_json(profile_path,profile)
        return {'verified':True,'kind':'NATIVE','native_verified':True,'scope':'CLASSIC_PHASE1_CURRENT_RUN_RAW_AND_OWNER_AUDIT','whole_project_complete':False}
