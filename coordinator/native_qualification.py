"""Explicit, source-specific Windows open-only canary; never invoked by queue fallback."""
import uuid
from datetime import datetime,timezone
from .contracts import validate_request
from .files import within,read_json,atomic_json,digest,relative_posix
from .lock import ExecutionLock
from .store import JobStore
from .settings import load_settings
from .native_context import bridge_fingerprint


def qualify_native(workspace,request):
    validate_request(request)
    if request['execution_kind']!='NATIVE' or request['operation']!='create':raise ValueError('NEW_NATIVE_REQUEST_REQUIRED')
    with ExecutionLock(workspace),JobStore(workspace) as store:
        from .recovery import reconcile_locked
        reconcile_locked(store)
        if store.native_recovery_required():raise ValueError('NATIVE_RECOVERY_REQUIRES_OWNERSHIP_REVIEW')
        from .native_execution import execute_bound
        # A crashed canary must remain visible to native cleanup admission.
        store.accept(request);store.transition(request['request_id'],'PREPARING',qualification=True,cleanup_proven=False)
        launched=False;clean=False
        def progress(**details):
            nonlocal launched,clean
            launched|=details.get('native_launch_attempted') is True
            clean|=details.get('native_cleanup_proven') is True
            store.progress(request['request_id'],**details)
        try:
            store.transition(request['request_id'],'RUNNING')
            execution=execute_bound(request,store.workspace,progress,lambda:False,qualification=True)
            binding=execution['binding'];campaign=binding['campaign'];did=request['source']['descriptor_id']
            proof=within(store.workspace,execution['proof_path'])
            q={'schema':'factory-native-qualification-v1','status':'PASS_BOUNDED_NATIVE_CANARY',
                'created_utc':datetime.now(timezone.utc).isoformat(),'valid_until_utc':campaign['valid_until_utc'],
                'machine_fingerprint':binding['machine_fingerprint'],'environment_sha256':campaign['environment_sha256'],
                'bridge_sha256':bridge_fingerprint(),'context_sha256':campaign['contexts'][did]['sha256'],
                'execution_proof':{'path':execution['proof_path'],'sha256':digest(proof)},
                'scope':'OPEN_COPY_AND_PROVE_OWNED_CLEANUP_NO_ENUMERATION_NO_EXPORT','production_activation':False}
            path=within(store.workspace,'state/native_qualifications/'+uuid.uuid4().hex+'.json');atomic_json(path,q,immutable=True)
            ref={'path':relative_posix(path,store.workspace),'sha256':digest(path)}
            settings=load_settings(store.workspace)
            if read_json(settings.campaign_profile)!=campaign:raise ValueError('CAMPAIGN_CHANGED_DURING_CANARY')
            campaign.setdefault('qualifications',{})[did]=ref;atomic_json(settings.campaign_profile,campaign)
            store.transition(request['request_id'],'CANCELLED',cleanup_proven=True,qualification_result=ref,canary_complete=True,sealed=False)
            return {'status':'PASS_BOUNDED_NATIVE_CANARY','qualification':ref,'native_exports':0,'whole_project_complete':False}
        except Exception as error:
            store.transition(request['request_id'],'FAILED',cleanup_proven=clean,native_launch_attempted=launched,error=str(error)[:512]);raise
