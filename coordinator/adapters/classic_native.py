"""Direct offline STEP 7 Classic adapter powered by bundled NativeReader Classic v1.

No Siemens SIMATIC Manager, no COM calls, no external child processes.
Strict read-only source integrity (`SOURCE_BEFORE` == `SOURCE_AFTER`) and full
Step7RunSafety RAW verification before receipt publication.
"""
from pathlib import Path

from ..classic_native_reader import (
    audit_native_reader,
    execute_native_reader,
    is_native_reader_request,
)
from ..contracts import validate_request
from ..delivery import validate_destination
from ..files import digest, source_path, validate_source_workspace


class NativeClassicAdapter:
    kind = 'NATIVE'

    def __init__(self, workspace):
        self.workspace = Path(workspace)
        self.cleanup_confirmed = True

    def preflight(self, request):
        try:
            doc = validate_request(request)
            if not is_native_reader_request(doc):
                return {'eligible': False, 'reasons': ['CLASSIC_NATIVE_ROUTE_REQUIRED']}
            source = source_path(doc['source']['path'])
            if source.suffix.lower() != '.s7p' or not source.is_file():
                return {'eligible': False, 'reasons': ['CLASSIC_NATIVE_SOURCE_REQUIRED']}
            if not (source.parent / 'ombstx').is_dir():
                return {'eligible': False, 'reasons': ['CLASSIC_NATIVE_CONTAINER_MISSING: ombstx']}
            if digest(source) != doc['source']['expected_sha256']:
                return {'eligible': False, 'reasons': ['CLASSIC_SOURCE_CHANGED']}
            validate_source_workspace(self.workspace, source)
            validate_destination(doc['delivery']['destination'], self.workspace, source)
            from ..classic_project_kind import inspect_classic_project
            try:
                composition = inspect_classic_project(source)
            except (OSError, ValueError):
                composition = {}
            if composition.get('kind') == 'STARTER_ONLY':
                return {'eligible': False, 'reasons': ['CLASSIC_STARTER_ADAPTER_REQUIRED']}
            return {'eligible': True, 'reasons': [], 'source_mode': 'ORIGINAL', 'classic_engine': 'native_reader'}
        except (OSError, ValueError, KeyError, RuntimeError) as error:
            return {'eligible': False, 'reasons': [str(error)]}

    def execute(self, request, emit, stop_requested):
        # Pure in-process Python reader: no external Siemens processes are ever spawned.
        self.cleanup_confirmed = True
        return execute_native_reader(self.workspace, request, emit, stop_requested)

    def audit(self, result, request):
        return audit_native_reader(self.workspace, result, request)
