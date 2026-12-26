"""Kernel-managed, nonblocking exclusive ownership; persistent file is not a flag."""
import os
from .files import within


class Busy(RuntimeError):pass


class ExecutionLock:
    def __init__(self, workspace, *, relative_path='state/jobs/coordinator.lock'):
        """Lock a workspace-relative file using an OS lock released on exit."""
        self.path=within(workspace,relative_path);self.file=None

    def __enter__(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        self.file=self.path.open('a+b')
        if self.path.stat().st_size==0:
            self.file.write(b'0');self.file.flush()
        self.file.seek(0)
        try:
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(self.file.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError as e:
            self.file.close();self.file=None
            if e.errno in (11,13,35,36):raise Busy('COORDINATOR_BUSY') from e
            raise
        return self

    def __exit__(self,*args):
        if self.file:
            if os.name=='nt':
                import msvcrt
                self.file.seek(0);msvcrt.locking(self.file.fileno(),msvcrt.LK_UNLCK,1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(),fcntl.LOCK_UN)
            self.file.close();self.file=None
