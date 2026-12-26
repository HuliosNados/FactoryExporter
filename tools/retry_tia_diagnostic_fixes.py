"""Dispatch explicitly selected attempts through the ordinary operator queue.

Project-specific campaign discovery and past authorizations are intentionally
kept outside source control. The caller supplies the current selected job IDs.
"""
from coordinator import managed_queue as queue
from coordinator.contracts import ACTIVE, TERMINAL
from coordinator.store import JobStore


def run_selected(workspace, identifiers, adapter_factory, progress=None):
    """Obey operator pause and native ownership; never dispatch a different ID."""
    if not identifiers or len(set(identifiers)) != len(identifiers):
        raise ValueError('SELECTED_RETRY_IDENTIFIERS_REQUIRED')
    results = []
    with queue._guard(workspace):
        snapshot = queue.snapshot(workspace)
        if snapshot['control']['mode'] not in ('idle', 'paused') or any(
                row['state'] in ACTIVE for row in snapshot['rows']):
            raise ValueError('SELECTED_RETRY_QUEUE_NOT_IDLE')
        queue.start(workspace)
        try:
            for identifier in identifiers:
                snapshot = queue.snapshot(workspace)
                if snapshot['control']['mode'] != 'running':
                    break
                waiting = next((row for row in snapshot['rows']
                                if row['pending_resume'] or row['state'] == 'QUEUED'), None)
                if not waiting or waiting['job_id'] != identifier or waiting['pending_resume']:
                    raise ValueError('SELECTED_RETRY_NEXT_PROJECT_CHANGED')
                queue.run_step(workspace, adapter_factory, expected_job_id=identifier)
                with JobStore(workspace, job_id=identifier) as store:
                    status = store.status(identifier)
                results.append(status)
                if progress:
                    progress(results)
                if status['state'] not in TERMINAL:
                    break
        finally:
            queue.pause(workspace)
    return results
