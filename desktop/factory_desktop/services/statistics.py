"""Statistics describe available records; they never infer engineering completeness."""
from collections import Counter


def compute_statistics(snapshot):
    projects = snapshot.get('projects', [])
    raws = snapshot.get('raws', [])
    present = {r.get('project_id') for r in raws}
    deferred=[p for p in projects if p.get('_raw_catalog_deferred')]
    present.update(p.get('id') for p in deferred if p.get('raw_count',0)>0)
    materialized=Counter(r.get('project_id') for r in raws)
    extra=sum(max(0,p.get('raw_count',0)-materialized[p.get('id')]) for p in deferred)
    unique = {}
    for row in raws:
        key = row.get('sha256') or row.get('path') or row.get('id')
        unique.setdefault(key, row.get('size', 0) or 0)
    result = dict(total_projects=len(projects), total_raws=len(raws)+extra, unique_raw_files=None if extra else len(unique),
                  raw_size_bytes=None if extra else sum(unique.values()), projects_with_raw=sum(p.get('id') in present for p in projects),
                  projects_without_raw=sum(p.get('id') not in present for p in projects),
                  unknown_identity=sum(p.get('identity_status') != 'REVIEWED' for p in projects),
                  accepted_projects=sum(p.get('metadata', {}).get('accepted_content', p.get('metadata', {}).get('accepted', False)) for p in projects),
                  accepted_metadata_projects=sum(p.get('metadata',{}).get('accepted_metadata',p.get('metadata',{}).get('accepted',False)) for p in projects),
                  complete_projects=sum(p.get('coverage', {}).get('complete') is True for p in projects),
                  verified_raws=sum(r.get('verification') == 'VERIFIED_MATCH' for r in raws),
                  errors=len(snapshot.get('errors', [])),
                  total_objects=sum(p.get('metadata', {}).get('object_count', 0) for p in projects),
                  by_format=dict(Counter(p.get('format') or 'UNKNOWN' for p in projects)),
                  by_version=dict(Counter(p.get('version') or 'UNKNOWN' for p in projects)),
                  by_status=dict(Counter(p.get('status') or 'UNKNOWN' for p in projects)))
    result.update(reviewed_physical_machines=len({p.get('asset_uuid') for p in projects if p.get('identity_status')=='REVIEWED' and p.get('asset_uuid')}),
                  partial_projects=sum(p.get('status')=='PARTIAL' for p in projects),
                  blocked_projects=sum(p.get('status')=='BLOCKED' for p in projects),
                  discovered_only_projects=sum(p.get('status')=='DISCOVERED_ONLY' for p in projects),
                  not_attempted_projects='UNKNOWN', closed_supported_queues='UNKNOWN',
                  direct_exports=sum(r.get('metadata',{}).get('evidence_class')=='DIRECT_NATIVE' for r in raws),
                  legacy_source_records=sum(r.get('metadata',{}).get('evidence_class')=='ACCEPTED_LEGACY_SOURCE' for r in raws),
                  parent_content_members='UNKNOWN', storage_used_bytes=sum(unique.values()),
                  storage_scope='ACCEPTED_UNIQUE_RAW_ONLY', last_successful_session='UNKNOWN',
                  common_failures='UNKNOWN', xml_structural_nodes=snapshot.get('engineering_summary',{}).get('xml_structural_nodes',0),
                  native_object_status=snapshot.get('engineering_summary',{}).get('native_object_status',{}),
                  source_states=dict(Counter(p.get('metadata',{}).get('source_state','UNKNOWN') for p in projects)))
    bulk_summaries=[v for v in snapshot.get('engineering_summary',{}).get('supplements',[]) if v.get('source_release')=='BULK1_ACCEPTED_20261024']
    if bulk_summaries:
        bulk=bulk_summaries[0]
        statuses=bulk.get('statuses',{})
        native=bulk.get('native_report_statistics',{})
        records={}
        for project in projects:
            for candidate in [project,*project.get('metadata',{}).get('accepted_snapshots',[])]:
                meta=candidate.get('metadata',{})
                if meta.get('source_release')=='BULK1_ACCEPTED_20261024' and meta.get('descriptor_id'):
                    records[meta['descriptor_id']]=meta.get('descriptor',{})
        parent_count=sum(row.get('tag_objects_with_verified_parent_content') or 0 for row in records.values())
        result.update(accepted_bulk1_tia_occurrences=bulk.get('tia_occurrences','UNKNOWN'),
            accepted_bulk1_with_direct_content=bulk.get('with_verified_direct_object','UNKNOWN'),
            cf1_direct_native_references=result['direct_exports'],
            direct_exports=native.get('new_verified_direct_objects','UNKNOWN'),
            direct_exports_scope='ACCEPTED_BULK1_NEW_NATIVE_OBJECTS_BENCHMARK_REEXPORTS_EXCLUDED',
            parent_content_members=parent_count, parent_content_members_scope='ACCEPTED_BULK1_TAG_OBJECTS_WITH_VERIFIED_PARENT_CONTENT',
            not_attempted_projects=statuses.get('NOT ATTEMPTED',0),
            closed_supported_queues=statuses.get('SUPPORTED_QUEUE_CLOSED_WITH_EXPLICIT_GAPS',0),
            blocked_projects=sum(value for key,value in statuses.items() if 'BLOCKED' in key),
            partial_projects=sum(value for key,value in statuses.items() if key.startswith('PARTIAL')),
            native_queue_statistics_scope='ACCEPTED_BULK1_120_TIA_OCCURRENCES',
            accepted_bulk1_raw_bound_occurrences=bulk.get('bound_native_raw_occurrences',0),
            accepted_bulk1_unbound_baseline=bulk.get('unbound_baseline_cas_records',0),
            last_accepted_native_report_utc=native.get('utc','UNKNOWN'),accepted_bulk1_statuses=statuses)
    failure_counts=Counter(e.get('code') or 'UNKNOWN' for e in snapshot.get('errors',[]))
    if failure_counts:
        result['common_failures']=[{'code':code,'count':count} for code,count in failure_counts.most_common(10)]
    result.update(projects=result['total_projects'], raws=result['total_raws'], objects=result['total_objects'])
    if extra:
        result.update(storage_used_bytes=None,storage_scope='SAVED_SUMMARIES_NOT_FULL_PAYLOAD_CENSUS',materialized_raw_records=len(raws))
    return result
