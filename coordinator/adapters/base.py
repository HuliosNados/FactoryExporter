"""Adapters cannot choose the public job state or certify their own output."""
from typing import Protocol


class InterruptedExecution(RuntimeError):pass
class StopRequested(RuntimeError):pass
class NeedsUserAction(RuntimeError):pass


class NativeQueuePause(RuntimeError):
    """A native prerequisite shared by pending jobs is temporarily unavailable."""

    def __init__(self, reason, detail=None, *, blocker_job_ids=()):
        super().__init__(reason)
        self.detail = detail
        self.blocker_job_ids = blocker_job_ids


class ExportAdapter(Protocol):
    kind: str
    def preflight(self, request: dict) -> dict: ...
    def execute(self, request: dict, emit, stop_requested) -> dict: ...
    def audit(self, result: dict, request: dict) -> dict: ...
