"""Plan from exact scope and actual RAW bytes; never infer a native retry from search absence."""
from .files import within,digest
from .contracts import uid,sha,text


def key(row):return (row['owner'],row['software'],row['object_id'])


def plan_gaps(requirements,evidence,capabilities):
    context=requirements['context']
    uid(context['asset_uuid']);sha(context['source_revision']);text(context['descriptor_id'])
    if context.get('reviewed') is not True:raise ValueError('CONTEXT_NOT_REVIEWED')
    if evidence['context']!=context or capabilities['context']!=context:raise ValueError('CONTEXT_REVISION_MISMATCH')
    items=requirements['items']
    if not isinstance(items,list) or len(items)>4096:raise ValueError('REQUIREMENT_BOUND')
    inventory={};records={}
    for row in capabilities['objects']:
        k=key(row)
        if k in inventory:raise ValueError('DUPLICATE_INVENTORY_KEY')
        inventory[k]=row
    for row in evidence['records']:
        k=key(row)
        if k in records:raise ValueError('DUPLICATE_EVIDENCE_KEY')
        records[k]=row
    decisions=[];tasks={}
    for item in items:
        k=key(item);family=capabilities['families'].get(item['family'],'UNSUPPORTED')
        action='BLOCKED';reason=family
        if k not in inventory:reason='OBJECT_NOT_IN_PINNED_INVENTORY'
        elif family=='SUPPORTED':
            row=records.get(k,{});raw=row.get('raw');valid=False
            if raw:
                try:
                    path=within(evidence['workspace'],raw['path'])
                    valid=path.stat().st_size==raw['bytes'] and digest(path)==raw['sha256']
                except (ValueError,OSError,KeyError):valid=False
            if valid:
                action='ALREADY_VERIFIED' if row.get('indexed') is True else 'OFFLINE_REBUILD'
                reason='VERIFIED_RAW_EXISTS'
            else:
                action='NATIVE_EXPORT';reason='RAW_MISSING_OR_INVALID'
                target={'owner':item['owner'],'software':item['software'],
                    'object_id':inventory[k].get('export_object_id',item['object_id'])}
                tasks[key(target)]=target
        decisions.append({**item,'action':action,'reason':reason})
    return {'schema':'factory-gap-plan-v1','context':context,'decisions':decisions,
        'native_tasks':list(tasks.values()),'whole_project_complete':False}
