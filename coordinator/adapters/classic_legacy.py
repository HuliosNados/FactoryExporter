"""Separate original-project legacy route; never falls through to copy-first."""
from pathlib import Path
from .base import NativeQueuePause


class LegacyClassicAdapter:
    kind='NATIVE'

    def __init__(self,workspace):
        self.workspace=Path(workspace).absolute()
        self.cleanup_confirmed=True

    def preflight(self,request):
        from ..classic_legacy import load_legacy_readiness
        try:load_legacy_readiness(self.workspace,request)
        except NativeQueuePause as error:
            return {'eligible':False,'reasons':[str(error)],'native_calls':0,
                    'pause_reason':str(error),'pause_detail':error.detail}
        except (ValueError,RuntimeError,OSError,KeyError) as error:
            return {'eligible':False,'reasons':[str(error)],'native_calls':0}
        return {'eligible':True,'reasons':[],'native_calls':0,'scope':'CLASSIC_ORIGINAL_PHASE1_PHASE2'}

    def execute(self,request,emit,stop_requested):
        from ..classic_legacy import execute_legacy
        admission=self.preflight(request)
        if admission.get('pause_reason'):
            raise NativeQueuePause(admission['pause_reason'],admission.get('pause_detail'))
        if not admission['eligible']:raise RuntimeError('CLASSIC_LEGACY_READINESS_REQUIRED')
        def progress(**details):
            if details.get('native_launch_attempted'):self.cleanup_confirmed=False
            if 'native_cleanup_proven' in details:self.cleanup_confirmed=details['native_cleanup_proven'] is True
            emit(**details)
        return execute_legacy(self.workspace,request,progress,stop_requested)

    def audit(self,result,request):
        from ..classic_legacy import audit_legacy
        return audit_legacy(self.workspace,result,request)
