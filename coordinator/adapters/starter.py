"""Coordinator native adapter for Siemens STARTER drive project exports."""
from pathlib import Path

from ..starter_export import audit_starter, execute_starter
from ..starter_readiness import validate_starter_environment


class StarterAdapter:
    """Isolated-copy 32-bit x86 COM adapter for Siemens STARTER ``.s7p`` projects."""

    kind = 'NATIVE'

    def __init__(self, workspace):
        self.workspace = Path(workspace).absolute()
        self.cleanup_confirmed = True

    def preflight(self, request):
        """Verify STARTER readiness without launching Siemens processes."""
        try:
            validate_starter_environment(self.workspace)
        except (OSError, ValueError, RuntimeError, KeyError) as error:
            return {'eligible': False, 'reasons': [str(error)], 'native_calls': 0}
        return {'eligible': True, 'reasons': [], 'native_calls': 0, 'scope': 'STARTER_HYBRID_PLUS'}

    def execute(self, request, emit, stop_requested):
        """Run isolated-copy STARTER export and track native cleanup proof."""
        admission = self.preflight(request)
        if not admission['eligible']:
            raise RuntimeError('; '.join(admission['reasons']) or 'STARTER_ENVIRONMENT_CHECK_REQUIRED')

        def progress(**details):
            if details.get('native_launch_attempted'):
                self.cleanup_confirmed = False
            if 'native_cleanup_proven' in details:
                self.cleanup_confirmed = details['native_cleanup_proven'] is True
            emit(**details)

        return execute_starter(self.workspace, request, progress, stop_requested)

    def audit(self, result, request):
        """Audit published STARTER artifacts, SHA-256 digests and invariants."""
        return audit_starter(self.workspace, result, request)
