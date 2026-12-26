"""One explicit, immutable original-project STEP7 batch; no Siemens on import."""
import copy
from pathlib import Path
from coordinator.batches import BatchSubmissionLock, make_batch, require_no_active_batch, submit_batch
from coordinator.files import no_links


def export_all_classic(workspace,destination,sources):
    """Read current COM originals, validate all, prepare once, submit and run scope."""
    # Materialize the entire click configuration before an external boundary.
    workspace=no_links(workspace)
    destination=str(destination or '')
    sources=tuple(str(value) for value in sources)
    with BatchSubmissionLock(workspace):
        require_no_active_batch(workspace)
        if not sources:raise ValueError('Не заданы исходные папки проектов Simatic Manager (SOURCE_ROOTS_REQUIRED)')
        for value in sources:
            source=no_links(value)
            if not Path(value).is_absolute() or not source.exists():
                raise ValueError('Недоступен исходный путь (SOURCE_ROOT_UNAVAILABLE): '+value)
        from coordinator.delivery import validate_destination
        if not destination:raise ValueError('Не выбрана папка выгрузки')
        target=validate_destination(destination,workspace)
        for value in sources:validate_destination(target,workspace,value)
        from coordinator.classic_legacy import read_catalog,load_legacy_readiness
        from coordinator.adapters.base import NativeQueuePause
        from .classic_catalog import build_catalog
        from .coordinator_jobs import bound_project_request,start_coordinator
        rows=copy.deepcopy(read_catalog(workspace))
        catalog=build_catalog(workspace,rows,str(target),sources=sources)
        projects=[row for row in catalog['projects'] if row.get('family') != 'STARTER']
        if not projects:
            scope=catalog['scope']
            raise ValueError('В COM нет исходных проектов в выбранных папках; исключено: '+str(scope['excluded_owned']+scope['excluded_outside']))
        blocked=[row for row in projects if not row['ready']]
        if blocked:
            raise ValueError('Недоступных исходных проектов: '+str(len(blocked))+' из '+str(len(projects))+'. '+
                             '; '.join(row['name']+' ['+row['path']+']: '+row['issues'] for row in blocked))
        requests=[bound_project_request(project,workspace,destination=str(target)) for project in projects]
        try:
            load_legacy_readiness(workspace,requests[0])
        except NativeQueuePause:
            pass  # The coordinator records and retries shared readiness after intake.
        # Source facts remain pinned to the captured requests; the coordinator
        # checks them again at native preflight rather than rebuilding this set.
        result=submit_batch(make_batch(requests,'Выгрузка всех проектов Simatic Manager · '+str(len(requests))),workspace)
        result['scope']=catalog['scope']
        result['coordinator']=start_coordinator(workspace,batch_id=result['batch_id'])
        return result
