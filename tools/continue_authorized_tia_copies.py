"""Check whether an operator's selected queue can continue after predecessors.

This module contains no project selection or authorization from a historical
campaign. It only classifies the supplied current queue state and starts no work.
"""


def continuation_state(predecessors, control, runner_active):
    """Return WAIT, MANUAL or READY without resuming stopped native work."""
    if runner_active:
        return 'WAIT'
    selected = predecessors['selected_job_ids']
    rows = predecessors.get('results', [])
    if control.get('error') or control.get('mode') not in ('paused', 'idle'):
        return 'MANUAL'
    if len(rows) != len(selected) or {row['job_id'] for row in rows} != set(selected):
        return 'MANUAL'
    if any(row['state'] not in ('SUCCEEDED', 'PARTIAL', 'FAILED', 'BLOCKED')
           or not row.get('cleanup_proven') for row in rows):
        return 'MANUAL'
    return 'READY'
