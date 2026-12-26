"""Fresh-root, atomic staging writer. Never updates an existing pack/catalog."""
from pathlib import Path
import hashlib,json,os,shutil,sqlite3,uuid
from tia_occurrence import VERSION,SCHEMA,ACCEPTED_RC_SHA,canonical,stable,child,sha_file,adapter_fingerprint
from tia_raw import retain_raw

DDL='''
CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE projects(project_key TEXT PRIMARY KEY,project_path TEXT NOT NULL);
CREATE TABLE occurrences(occurrence_id TEXT PRIMARY KEY,project_key TEXT REFERENCES projects,asset_uuid TEXT NOT NULL,envelope_path TEXT NOT NULL,envelope_sha TEXT NOT NULL,generation TEXT NOT NULL,data_json TEXT NOT NULL);
CREATE TABLE components(component_id TEXT PRIMARY KEY,occurrence_id TEXT REFERENCES occurrences,native_owner_id TEXT NOT NULL,data_json TEXT NOT NULL);
CREATE TABLE plc_programs(program_instance_id TEXT PRIMARY KEY,component_id TEXT REFERENCES components,occurrence_id TEXT REFERENCES occurrences,native_software_id TEXT,context_kind TEXT NOT NULL,data_json TEXT NOT NULL);
CREATE TABLE native_objects(object_id TEXT PRIMARY KEY,occurrence_id TEXT REFERENCES occurrences,project_key TEXT REFERENCES projects,native_identity TEXT NOT NULL,component_id TEXT REFERENCES components,program_instance_id TEXT REFERENCES plc_programs,native_owner_id TEXT,native_software_id TEXT,name TEXT,native_type TEXT NOT NULL,data_json TEXT NOT NULL,UNIQUE(occurrence_id,native_identity));
CREATE TABLE raw_artifacts(sha256 TEXT PRIMARY KEY,size_bytes INTEGER NOT NULL,object_locator TEXT NOT NULL);
CREATE TABLE raw_references(ref_id TEXT PRIMARY KEY,object_id TEXT REFERENCES native_objects,occurrence_id TEXT REFERENCES occurrences,project_key TEXT REFERENCES projects,sha256 TEXT REFERENCES raw_artifacts,native_owner_id TEXT,native_software_id TEXT,media_type TEXT NOT NULL,data_json TEXT NOT NULL);
CREATE TABLE sources(source_key TEXT PRIMARY KEY,project_key TEXT REFERENCES projects,occurrence_id TEXT REFERENCES occurrences,ref_id TEXT UNIQUE REFERENCES raw_references,sha256 TEXT REFERENCES raw_artifacts,object_locator TEXT NOT NULL,bytes INTEGER NOT NULL);
CREATE TABLE xml_nodes(node_id TEXT PRIMARY KEY,ref_id TEXT REFERENCES raw_references,object_id TEXT REFERENCES native_objects,occurrence_id TEXT REFERENCES occurrences,selector_json TEXT NOT NULL,data_json TEXT NOT NULL);
CREATE TABLE plc_blocks(block_instance_id TEXT PRIMARY KEY,object_id TEXT REFERENCES native_objects,ref_id TEXT REFERENCES raw_references,node_id TEXT REFERENCES xml_nodes,component_id TEXT REFERENCES components,program_instance_id TEXT REFERENCES plc_programs,occurrence_id TEXT REFERENCES occurrences,name TEXT,number TEXT,block_type TEXT,language TEXT,data_json TEXT NOT NULL);
CREATE TABLE occurrence_owners(object_id TEXT PRIMARY KEY REFERENCES native_objects,occurrence_id TEXT REFERENCES occurrences,native_owner_id TEXT,native_software_id TEXT);
CREATE TABLE collection_coverage(occurrence_id TEXT PRIMARY KEY REFERENCES occurrences,data_json TEXT NOT NULL);
CREATE INDEX native_names ON native_objects(name,occurrence_id,component_id,program_instance_id);
CREATE INDEX raw_scope ON raw_references(occurrence_id,object_id);
'''
FIELDS={
 'components':'component_id occurrence_id native_owner_id',
 'plc_programs':'program_instance_id component_id occurrence_id native_software_id context_kind',
 'native_objects':'object_id occurrence_id project_key native_identity component_id program_instance_id native_owner_id native_software_id name native_type',
 'raw_references':'ref_id object_id occurrence_id project_key sha256 native_owner_id native_software_id media_type',
 'plc_blocks':'block_instance_id object_id ref_id node_id component_id program_instance_id occurrence_id name number block_type language'}

def insert(c,table,row):
    fields=FIELDS[table].split();columns=fields+['data_json'];values=[row.get(k) for k in fields]+[canonical(row).decode()]
    c.execute('INSERT INTO '+table+'('+','.join(columns)+') VALUES('+','.join('?' for _ in columns)+')',values)

def build_staging_pack(projections,scope,root,workspace):
    root=Path(root).resolve();workspace=Path(workspace).resolve()
    if root==workspace or not root.is_relative_to(workspace) or root.exists():raise ValueError('OUTPUT_MUST_BE_FRESH_STAGING_CHILD')
    marker=workspace/'.TIA_STAGING_WORKSPACE.json'
    if not marker.is_file() or json.loads(marker.read_text())['purpose']!='TIA_DISPOSABLE_STAGING':raise ValueError('STAGING_WORKSPACE_SENTINEL_REQUIRED')
    child(workspace,root.relative_to(workspace).as_posix())
    if not projections:raise ValueError('NO_VERIFIED_OCCURRENCES')
    ids=[p['occurrence_id'] for p in projections]
    if len(ids)!=len(set(ids)):raise ValueError('DUPLICATE_OCCURRENCE')
    stage=workspace/('.tia_build_'+uuid.uuid4().hex);stage.mkdir()
    try:
        provenance=stage/'provenance';provenance.mkdir()
        bundle=projections[0]['verified'].bundle
        if sha_file(bundle.path)!=ACCEPTED_RC_SHA:raise ValueError('SOURCE_RC_CHANGED_DURING_IMPORT')
        shutil.copyfile(bundle.path,provenance/'RC1.zip')
        (provenance/'registry.csv').write_bytes(scope.registry_bytes);(provenance/'bindings.csv').write_bytes(scope.binding_bytes)
        summaries=[]
        for asset in sorted({p['asset_uuid'] for p in projections}):
            group=[p for p in projections if p['asset_uuid']==asset]
            adapter_sha=adapter_fingerprint()
            revision=stable('rev',VERSION,adapter_sha,asset,sorted((p['occurrence_id'],p['verified'].seal) for p in group))
            rev=stage/asset/'revisions'/revision;rev.mkdir(parents=True)
            connection=sqlite3.connect(rev/'index.sqlite');connection.execute('PRAGMA foreign_keys=ON');connection.executescript(DDL)
            projects={p['project_key']:p['verified'].descriptor['full_path'] for p in group}
            try:
                connection.executemany('INSERT INTO metadata VALUES(?,?)',[('schema',SCHEMA),('adapter_version',VERSION),('adapter_code_sha256',adapter_sha),('asset_uuid',asset),('revision_id',revision)])
                connection.executemany('INSERT INTO projects VALUES(?,?)',sorted(projects.items()))
                artifacts={}
                for p in group:
                    verified=p['verified'];contract=verified.contract
                    if verified.scope.pins!=scope.pins:raise ValueError('MIXED_REVIEWED_INPUTS')
                    scope.admit(asset,p['project_key'],verified.descriptor['full_path'])
                    info=dict(occurrence_id=p['occurrence_id'],project_key=p['project_key'],asset_uuid=asset,envelope_path=verified.envelope_path,
                        envelope_sha=verified.seal,generation=verified.apis[0]['generation'],descriptor=verified.descriptor,source_manifest=contract['source_container_manifest_sha256'],apis=verified.apis)
                    connection.execute('INSERT INTO occurrences VALUES(?,?,?,?,?,?,?)',tuple(info[k] for k in ('occurrence_id','project_key','asset_uuid','envelope_path','envelope_sha','generation'))+(canonical(info).decode(),))
                    for table,records in (('components',p['components']),('plc_programs',p['programs']),('native_objects',p['objects'])):
                        for r in records:insert(connection,table,r)
                    for r in p['raw_references']:
                        data=bundle.evidence(r['origin']['bundle_relative_path']);locator=retain_raw(stage,data,r['sha256'],r['size_bytes']);del data
                        old=artifacts.get(r['sha256'])
                        if old and old!=(r['size_bytes'],locator):raise ValueError('ARTIFACT_SIZE_CONFLICT')
                        if not old:
                            connection.execute('INSERT INTO raw_artifacts VALUES(?,?,?)',(r['sha256'],r['size_bytes'],locator));artifacts[r['sha256']]=(r['size_bytes'],locator)
                        insert(connection,'raw_references',r)
                        connection.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?)',(r['ref_id'],r['project_key'],r['occurrence_id'],r['ref_id'],r['sha256'],locator,r['size_bytes']))
                    for r in p['xml_nodes']:
                        connection.execute('INSERT INTO xml_nodes VALUES(?,?,?,?,?,?)',(r['node_id'],r['ref_id'],r['object_id'],r['occurrence_id'],canonical(r['selector']).decode(),canonical(r).decode()))
                    for r in p['plc_blocks']:insert(connection,'plc_blocks',r)
                    connection.executemany('INSERT INTO occurrence_owners VALUES(?,?,?,?)',[(r['object_id'],r['occurrence_id'],r['native_owner_id'],r['native_software_id']) for r in p['objects']])
                    connection.execute('INSERT INTO collection_coverage VALUES(?,?)',(p['occurrence_id'],canonical(p['coverage']).decode()))
                if connection.execute('PRAGMA foreign_key_check').fetchall():raise ValueError('STAGING_FOREIGN_KEY_FAILURE')
                if connection.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('STAGING_INDEX_INTEGRITY')
                counts={t:connection.execute('SELECT COUNT(*) FROM '+t).fetchone()[0] for t in ('projects','occurrences','components','plc_programs','native_objects','raw_references','xml_nodes','plc_blocks')}
                if not counts['native_objects'] or not counts['raw_references']:raise ValueError('EMPTY_NATIVE_OR_RAW_PACK')
                connection.commit()
            finally:connection.close()
            registry,_=scope.records();meta=next(r for r in registry if r['AssetUuid']==asset)
            manifest=dict(schema=SCHEMA,adapter_version=VERSION,adapter_code_sha256=adapter_sha,asset_id=asset,revision_id=revision,physical_identity=dict(asset_uuid=asset,projects=sorted(projects)),
                projects=sorted(projects),occurrences=sorted(p['occurrence_id'] for p in group),index_sha256=sha_file(rev/'index.sqlite'),reviewed_input_hashes=scope.pins,
                rc_bundle_sha256=ACCEPTED_RC_SHA,envelopes=[dict(path=p['verified'].envelope_path,seal=p['verified'].seal) for p in group],counts=counts,
                complete=False,scope='SELECTED_ENVELOPE_OBJECTS_ONLY',hmi_physical_cpu_binding='UNKNOWN',production_integration=False)
            (rev/'manifest.json').write_bytes(canonical(manifest))
            asset_json=dict(asset_id=asset,physical_asset_uuid=asset,canonical_name=meta['DisplayName'],aliases=[meta['DisplayName']],active_revision=revision,schema=SCHEMA)
            (stage/asset/'asset.json').write_bytes(canonical(asset_json));summaries.append(manifest)
        (stage/'BUILD_MANIFEST.json').write_bytes(canonical(dict(schema=SCHEMA,assets=summaries,production_integration=False)))
        from staging_query import StagingScope
        for manifest in summaries:
            with StagingScope(stage,manifest['asset_id']):pass
        stage.rename(root)
        return dict(output_root=str(root),schema=SCHEMA,assets=summaries,production_integration=False)
    except Exception as error:
        (stage/'FAILED.json').write_bytes(canonical(dict(error=repr(error),failed_stage_preserved=True)))
        raise
