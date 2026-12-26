"""Queue boundary for isolated WinCC flexible exports."""
from pathlib import Path

from ..winccflex_export import audit_winccflex, execute_winccflex, inventory
from ..winccflex_readiness import compatibility_issue, validate_winccflex_environment


class WinCCFlexAdapter:
    kind = 'NATIVE'

    def __init__(self, workspace):
        self.workspace = Path(workspace).absolute()
        self.cleanup_confirmed = True

    def preflight(self, request):
        try:
            profile = validate_winccflex_environment(self.workspace)
            panels, _ = inventory(request['source']['path'])
            if issue := compatibility_issue(panels, profile['major']):
                raise ValueError(issue)
        except (OSError,ValueError,RuntimeError,KeyError) as exc:
            return dict(eligible=False,reasons=[str(exc)],native_calls=0)
        return dict(eligible=True,reasons=[],native_calls=0,scope='WINCC_FLEX_PROJECT')

    def execute(self, request, emit, stop_requested):
        def progress(**details):
            if details.get('native_launch_attempted'):
                self.cleanup_confirmed = False
            if details.get('native_cleanup_proven') is True:
                self.cleanup_confirmed = True
            emit(**details)
        return execute_winccflex(self.workspace,request,progress,stop_requested)

    def audit(self, result, request):
        return audit_winccflex(self.workspace,result,request)
