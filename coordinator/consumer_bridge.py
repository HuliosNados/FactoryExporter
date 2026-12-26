"""Read versioned Consumer data in an isolated interpreter.

Runtime resource availability and data integrity are independent of historical
source fingerprints. Exact source audits remain available to release tooling.
"""
import json
import subprocess
import sys
from pathlib import Path
from .files import digest,within,read_json,no_links,canonical

PACKAGE_ROOT=Path(__file__).resolve().parents[1]
CODE=PACKAGE_ROOT/'dependencies/consumer/CODE'
TRUSTED_SEAL=None  # Callers may still supply a particular catalog revision.
RUNTIME_FILES=('cross_format/consumer.py','cross_format/build.py',
               'base/tools/python/machine_model.py','base/tools/python/pack_core.py')


def verify_code(*, audit=False):
    """Require runtime modules; optionally audit an exact distributed release.

    Source edits, extra documentation and newline conversion do not revoke the
    installed runtime. An explicit release audit uses the original full manifest.
    """
    for name in RUNTIME_FILES:
        if not within(CODE,name).is_file():raise ValueError('CONSUMER_RUNTIME_RESOURCE_MISSING:'+name)
    if not audit:return
    manifest=read_json(CODE.parent/'CODE_MANIFEST.json')
    expected={row['path']:row for row in manifest['files']}
    actual={p.relative_to(CODE).as_posix() for p in CODE.rglob('*') if p.is_file()}
    if actual!=set(expected):raise ValueError('CONSUMER_CODE_MEMBERSHIP_CHANGED')
    for name,row in expected.items():
        path=within(CODE,name)
        if path.stat().st_size!=row['size'] or digest(path)!=row['sha256']:raise ValueError('CONSUMER_CODE_PIN_CHANGED')


def consumer_interpreter():
    """Select the source interpreter or the stdlib runtime shipped beside the EXE."""
    if not getattr(sys,'frozen',False):return sys.executable
    interpreter=Path(sys.executable).absolute().parent/'runtime/python.exe'
    if not interpreter.is_file():raise ValueError('CONSUMER_PRIVATE_PYTHON_MISSING')
    return str(interpreter)


class ConsumerBridge:
    def __init__(self,root,frozen_base,trusted_seal=None):
        self.root=no_links(root).resolve();self.base=no_links(frozen_base).resolve()
        actual=digest(self.root/'CATALOG.json');self.seal=trusted_seal or actual
        if actual!=self.seal:raise ValueError('CATALOG_TRUST_SEAL_MISMATCH')
        if self.base!=(CODE/'base').resolve():raise ValueError('FROZEN_BASE_PATH_NOT_BUNDLED')
        verify_code()

    def query(self,operation,asset=None,**filters):
        if operation not in ('verify','summary','controllers','coverage','page','get','raw','block'):
            raise ValueError('CONSUMER_OPERATION_UNSUPPORTED')
        verify_code()
        data={'root':str(self.root),'base':str(self.base),'seal':self.seal,
            'operation':operation,'asset':asset,'filters':filters}
        result=subprocess.run([consumer_interpreter(),'-I','-B',str(PACKAGE_ROOT/'coordinator/consumer_worker.py')],
            input=canonical(data),capture_output=True,timeout=60)
        if len(result.stdout)>16*1024*1024:raise ValueError('CONSUMER_RESPONSE_BOUND')
        try:response=json.loads(result.stdout)
        except (ValueError,UnicodeDecodeError):raise ValueError('CONSUMER_WORKER_PROTOCOL') from None
        if result.returncode!=0 or response.get('status')!='OK':raise ValueError(response.get('error','CONSUMER_DENIED'))
        verify_code()
        return response['result']


def verify_consumer(root,frozen_base,trusted_seal):
    return ConsumerBridge(root,frozen_base,trusted_seal).query('verify')
