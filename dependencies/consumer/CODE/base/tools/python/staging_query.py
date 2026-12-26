"""Fail-closed typed staging reader; every result remains owner/occurrence scoped."""
from pathlib import Path
import hashlib,json,sqlite3,uuid
from tia_occurrence import SCHEMA,VERSION,ACCEPTED_RC_SHA,RCBundle,ReviewedScope,validate_occurrence,canonical,stable,child,sha_file,decode,adapter_fingerprint
from tia_projection import occurrence_id,object_id,ref_id,component_id,program_id
from tia_raw import media_type,validate_selector

def load_json(p):
    if p.stat().st_size>64*1024*1024:raise ValueError('METADATA_SIZE_BOUND')
    return json.loads(p.read_bytes())

class StagingScope:
    def __init__(self,root,asset,revision=None):
        self.c=None;self.bundle=None;self.root=Path(root).resolve();self.asset=asset
        try:self._open(revision)
        except Exception:self.close();raise
    def _open(self,revision):
        try:
            if str(uuid.UUID(self.asset))!=self.asset:raise ValueError()
        except (ValueError,TypeError,AttributeError):raise ValueError('UNKNOWN_ASSET')
        asset_path=child(self.root,self.asset+'/asset.json')
        if not asset_path.is_file():raise ValueError('UNKNOWN_ASSET')
        a=load_json(asset_path)
        if a.get('asset_id')!=self.asset:raise ValueError('ASSET_JSON_ASSET_MISMATCH')
        if a.get('physical_asset_uuid')!=self.asset:raise ValueError('ASSET_JSON_UUID_MISMATCH')
        rid=revision or a.get('active_revision');self.rid=rid
        self.rev=child(self.root,self.asset+'/revisions/'+str(rid));manifest_path=self.rev/'manifest.json'
        if not manifest_path.is_file():raise ValueError('UNKNOWN_REVISION')
        m=load_json(manifest_path);self.manifest=m
        if m.get('schema')!=SCHEMA:raise ValueError('STAGING_SCHEMA_MISMATCH')
        # Producer code hashes are historical provenance, not reader admission.
        if m.get('asset_id')!=self.asset:raise ValueError('MANIFEST_ASSET_MISMATCH')
        if m.get('physical_identity',{}).get('asset_uuid')!=self.asset:raise ValueError('MANIFEST_UUID_MISMATCH')
        if m.get('revision_id')!=rid:raise ValueError('MANIFEST_REVISION_MISMATCH')
        if m.get('complete') is not False or m.get('production_integration') is not False or m.get('hmi_physical_cpu_binding')!='UNKNOWN':raise ValueError('UNPROVEN_COMPLETENESS_OR_BINDING')
        index=child(self.rev,'index.sqlite');self.index=index
        if not index.is_file() or index.stat().st_size>512*1024*1024 or sha_file(index)!=m.get('index_sha256'):raise ValueError('INDEX_HASH_MISMATCH')
        self.c=sqlite3.connect(index.as_uri()+'?mode=ro&immutable=1',uri=True);self.c.row_factory=sqlite3.Row
        self.c.execute('PRAGMA query_only=ON');self.c.execute('PRAGMA cache_size=-2048')
        meta=dict(self.c.execute('SELECT key,value FROM metadata'))
        if meta.get('asset_uuid')!=self.asset:raise ValueError('INDEX_ASSET_MISMATCH')
        if meta.get('revision_id')!=rid:raise ValueError('INDEX_REVISION_MISMATCH')
        if meta.get('schema')!=SCHEMA:raise ValueError('INDEX_SCHEMA_MISMATCH')
        if meta.get('adapter_code_sha256')!=m['adapter_code_sha256']:raise ValueError('INDEX_ADAPTER_MISMATCH')
        projects={r['project_key']:r['project_path'] for r in self.c.execute('SELECT * FROM projects')}
        if not projects or set(projects)!=set(m['projects']) or set(projects)!=set(m['physical_identity']['projects']):raise ValueError('PROJECT_SET_MISMATCH')
        if self.c.execute('PRAGMA foreign_key_check').fetchone():raise ValueError('FOREIGN_KEY_SCOPE_FAILURE')
        scope=ReviewedScope(child(self.root,'provenance/registry.csv').read_bytes(),child(self.root,'provenance/bindings.csv').read_bytes())
        if scope.pins!=m['reviewed_input_hashes']:raise ValueError('REVIEWED_INPUT_PIN_MISMATCH')
        self.bundle=RCBundle(child(self.root,'provenance/RC1.zip'))
        self.expected_objects={};self.expected_refs={};expected_components={};expected_programs={};expected_occurrences={};legacy_occurrences=set()
        for entry in m['envelopes']:
            contract=self.bundle.json(entry['path']);verified=validate_occurrence(contract,self.bundle,scope,entry['path'])
            if entry['seal']!=verified.seal or contract['asset_uuid']!=self.asset:raise ValueError('FOREIGN_ENVELOPE_OR_SEAL')
            occ=occurrence_id(contract)
            if occ in expected_occurrences:raise ValueError('DUPLICATE_OCCURRENCE')
            if contract['project_key'] not in projects or projects[contract['project_key']]!=verified.descriptor['full_path']:raise ValueError('REVIEWED_PROJECT_PATH_MISMATCH')
            expected_occurrences[occ]=(verified,contract)
            legacy=verified.apis[0]['generation']=='13'
            if legacy:legacy_occurrences.add(occ)
            for obj in contract['objects']:
                oid=object_id(self.asset,occ,obj['identity_key']);self.expected_objects[oid]=(occ,contract['project_key'],obj)
                owner=obj['controller_or_hmi_id'];software=obj['software_instance_id']
                if owner:
                    cid=component_id(self.asset,occ,owner);pid=program_id(self.asset,occ,owner,software)
                    expected_components[cid]=(occ,owner)
                    if software is not None or legacy:expected_programs[pid]=(cid,occ,software,'LegacyControllerTarget' if software is None else 'NativeSoftwareInstance')
                for ref in obj['raw_evidence']:
                    key=ref_id(self.asset,occ,obj['identity_key'],ref)
                    if key in self.expected_refs:raise ValueError('DUPLICATE_RAW_REFERENCE')
                    self.expected_refs[key]=(oid,occ,contract['project_key'],owner,software,ref)
        if set(expected_occurrences)!=set(m['occurrences']):raise ValueError('OCCURRENCE_SET_MISMATCH')
        occurrence_rows=list(self.c.execute('SELECT * FROM occurrences'))
        if {r['occurrence_id'] for r in occurrence_rows}!=set(expected_occurrences):raise ValueError('INDEX_OCCURRENCE_SET_MISMATCH')
        for r in occurrence_rows:
            verified,contract=expected_occurrences[r['occurrence_id']]
            if (r['project_key']!=contract['project_key'] or r['asset_uuid']!=self.asset or r['envelope_path']!=verified.envelope_path or
                r['envelope_sha']!=verified.seal or r['generation']!=verified.apis[0]['generation']):raise ValueError('INDEX_OCCURRENCE_SCOPE_MISMATCH')
        if {r[0] for r in self.c.execute('SELECT component_id FROM components')}!=set(expected_components):raise ValueError('COMPONENT_SET_MISMATCH')
        for r in self.c.execute('SELECT * FROM components'):
            if (r['occurrence_id'],r['native_owner_id'])!=expected_components[r['component_id']]:raise ValueError('COMPONENT_OWNER_MISMATCH')
        if {r[0] for r in self.c.execute('SELECT program_instance_id FROM plc_programs')}!=set(expected_programs):raise ValueError('PROGRAM_SET_MISMATCH')
        for r in self.c.execute('SELECT * FROM plc_programs'):
            if tuple(r[k] for k in ('component_id','occurrence_id','native_software_id','context_kind'))!=expected_programs[r['program_instance_id']]:raise ValueError('SOFTWARE_OWNER_MISMATCH')
        if {r[0] for r in self.c.execute('SELECT object_id FROM native_objects')}!=set(self.expected_objects):raise ValueError('OBJECT_SET_MISMATCH')
        for r in self.c.execute('SELECT * FROM native_objects'):
            occ,project,obj=self.expected_objects[r['object_id']];owner=obj['controller_or_hmi_id'];software=obj['software_instance_id']
            expected=(occ,project,obj['identity_key'],component_id(self.asset,occ,owner) if owner else None,program_id(self.asset,occ,owner,software) if owner and (software is not None or occ in legacy_occurrences) else None,owner,software,obj['name'],obj['native_type'])
            if tuple(r[k] for k in ('occurrence_id','project_key','native_identity','component_id','program_instance_id','native_owner_id','native_software_id','name','native_type'))!=expected:raise ValueError('NATIVE_OWNER_OR_IDENTITY_MISMATCH')
            data=json.loads(r['data_json'])
            if data['native_payload']!=obj['native_payload'] or data['native_owner_path']!=obj['native_owner_path'] or data['physical_component_binding_inferred'] is not False:raise ValueError('NATIVE_PAYLOAD_OR_INFERENCE_MISMATCH')
        if {r[0] for r in self.c.execute('SELECT ref_id FROM raw_references')}!=set(self.expected_refs):raise ValueError('RAW_REFERENCE_SET_MISMATCH')
        for r in self.c.execute('SELECT * FROM raw_references'):
            oid,occ,project,owner,software,ref=self.expected_refs[r['ref_id']]
            if tuple(r[k] for k in ('object_id','occurrence_id','project_key','sha256','native_owner_id','native_software_id','media_type'))!=(oid,occ,project,ref['sha256'],owner,software,media_type(ref['bundle_relative_path'])):raise ValueError('RAW_OWNER_OR_OCCURRENCE_MISMATCH')
            data=json.loads(r['data_json'])
            if data['origin']!=ref or data['evidence_class']!='DIRECT_NATIVE':raise ValueError('RAW_NATIVE_CLAIM_MISMATCH')
        source_rows=list(self.c.execute('SELECT * FROM sources'))
        if {r['source_key'] for r in source_rows}!=set(self.expected_refs):raise ValueError('SOURCE_SET_MISMATCH')
        for r in source_rows:
            oid,occ,project,owner,software,ref=self.expected_refs[r['source_key']]
            locator='source_objects/'+ref['sha256'][:2]+'/'+ref['sha256']
            if tuple(r[k] for k in ('project_key','occurrence_id','ref_id','sha256','object_locator','bytes'))!=(project,occ,r['source_key'],ref['sha256'],locator,ref['size_bytes']):raise ValueError('SOURCE_PROJECT_OR_RAW_SCOPE_MISMATCH')
        artifacts={r['sha256']:r for r in self.c.execute('SELECT * FROM raw_artifacts')}
        if set(artifacts)!={v[-1]['sha256'] for v in self.expected_refs.values()}:raise ValueError('ARTIFACT_SET_MISMATCH')
        for *_,ref in self.expected_refs.values():
            a=artifacts[ref['sha256']]
            if a['size_bytes']!=ref['size_bytes'] or a['object_locator']!='source_objects/'+ref['sha256'][:2]+'/'+ref['sha256']:raise ValueError('ARTIFACT_LOCATOR_OR_SIZE_MISMATCH')
        for r in self.c.execute('SELECT * FROM occurrence_owners'):
            if r['object_id'] not in self.expected_objects:raise ValueError('OWNER_CLOSURE_MISMATCH')
            occ,_,obj=self.expected_objects[r['object_id']]
            if (r['occurrence_id'],r['native_owner_id'],r['native_software_id'])!=(occ,obj['controller_or_hmi_id'],obj['software_instance_id']):raise ValueError('OWNER_CLOSURE_MISMATCH')
        if self.c.execute('SELECT COUNT(*) FROM occurrence_owners').fetchone()[0]!=len(self.expected_objects):raise ValueError('OWNER_CLOSURE_INCOMPLETE')
        for r in self.c.execute('SELECT * FROM xml_nodes'):
            if r['ref_id'] not in self.expected_refs:raise ValueError('XML_REFERENCE_SCOPE_MISMATCH')
            oid,occ,*_=self.expected_refs[r['ref_id']];selector=json.loads(r['selector_json']);data=json.loads(r['data_json'])
            if r['object_id']!=oid or r['occurrence_id']!=occ or r['node_id']!=stable('xmlnode',r['ref_id'],selector) or data['selector']!=selector or data['physical_cpu_binding']!='UNKNOWN':raise ValueError('XML_OWNER_OR_SELECTOR_SCOPE_MISMATCH')
        for r in self.c.execute('SELECT * FROM plc_blocks'):
            oid,occ,*_=self.expected_refs[r['ref_id']];_,_,obj=self.expected_objects[oid];owner=obj['controller_or_hmi_id'];software=obj['software_instance_id']
            if (r['object_id'],r['occurrence_id'],r['component_id'],r['program_instance_id'])!=(oid,occ,component_id(self.asset,occ,owner),program_id(self.asset,occ,owner,software)):raise ValueError('PLC_BLOCK_OWNER_MISMATCH')
        coverages=list(self.c.execute('SELECT * FROM collection_coverage'))
        if {r['occurrence_id'] for r in coverages}!=set(expected_occurrences):raise ValueError('COVERAGE_SET_MISMATCH')
        for r in coverages:
            data=json.loads(r['data_json']);_,c=expected_occurrences[r['occurrence_id']]
            if data['complete'] is not False or data['all_project_api_coverage'] is not False or data['status']!=c['status'] or data['inventory_reference']!=c['inventory_state'] or data['inventory_state']!=json.loads(self.bundle.evidence(c['inventory_state']['bundle_relative_path'])):raise ValueError('COVERAGE_PROMOTION_OR_SUBSTITUTION')
        if sha_file(index)!=m['index_sha256']:raise ValueError('INDEX_CHANGED_DURING_VALIDATION')
    def read_raw(self,reference_id,occurrence=None,owner=None):
        if reference_id not in self.expected_refs:raise ValueError('EVIDENCE_NOT_FOUND')
        oid,occ,project,native_owner,software,ref=self.expected_refs[reference_id]
        if occurrence is not None and occurrence!=occ:raise ValueError('EVIDENCE_OUTSIDE_OCCURRENCE')
        if owner is not None and owner!=native_owner:raise ValueError('EVIDENCE_OUTSIDE_NATIVE_OWNER')
        path=child(self.root,'source_objects/'+ref['sha256'][:2]+'/'+ref['sha256'])
        if not path.is_file() or path.stat().st_size!=ref['size_bytes'] or sha_file(path)!=ref['sha256']:raise ValueError('RAW_HASH_MISMATCH_OR_MISSING')
        data=path.read_bytes()
        if hashlib.sha256(data).hexdigest()!=ref['sha256']:raise ValueError('RAW_CHANGED_DURING_READ')
        return data
    def read_text_evidence(self,node_id,occurrence=None,owner=None):
        r=self.c.execute('SELECT * FROM xml_nodes WHERE node_id=?',(node_id,)).fetchone()
        if not r:raise ValueError('EVIDENCE_NOT_FOUND')
        ref=self.expected_refs[r['ref_id']][-1]
        if media_type(ref['bundle_relative_path'])!='application/xml':raise ValueError('TEXT_EVIDENCE_REQUIRES_XML')
        data=self.read_raw(r['ref_id'],occurrence,owner);actual=validate_selector(data,json.loads(r['selector_json']));stored=json.loads(r['data_json'])
        if any(stored.get(k)!=value for k,value in actual.items()):raise ValueError('NORMALIZED_XML_DIFFERS_FROM_RAW')
        text=decode(data)
        return dict(node_id=node_id,reference_id=r['ref_id'],source_sha256=ref['sha256'],text=text,line_start=1,line_end=len(text.splitlines()),
            selector=actual['selector'],node=actual,text_scope='WHOLE_ORIGINAL_XML_WITH_STRUCTURAL_SELECTOR',physical_cpu_binding='UNKNOWN')
    def list_nodes(self,xml_type=None,after='',limit=25):
        if type(limit) is not int or not 1<=limit<=100:raise ValueError('PAGE_LIMIT_BOUND')
        sql='SELECT node_id FROM xml_nodes WHERE node_id>?';args=[after]
        if xml_type:sql+=" AND json_extract(selector_json,'$.element_type')=?";args.append(xml_type)
        sql+=' ORDER BY node_id LIMIT ?';args.append(limit+1)
        rows=list(self.c.execute(sql,args));items=[]
        for row in rows[:limit]:
            verified=self.read_text_evidence(row['node_id']);ref=self.expected_refs[verified['reference_id']]
            items.append(dict(node_id=row['node_id'],ref_id=verified['reference_id'],object_id=ref[0],occurrence_id=ref[1],project_key=ref[2],
                native_owner_id=ref[3],native_software_id=ref[4],source_sha256=verified['source_sha256'],node=verified['node']))
        return dict(items=items,next_cursor=rows[limit-1]['node_id'] if len(rows)>limit else None,physical_cpu_binding='UNKNOWN')
    def close(self):
        if self.c:self.c.close();self.c=None
        if self.bundle:self.bundle.close();self.bundle=None
    def __enter__(self):return self
    def __exit__(self,*args):self.close()

def resolve_alias(root,alias):
    matches=[]
    for p in Path(root).glob('*/asset.json'):
        data=load_json(p)
        if alias.casefold() in {a.casefold() for a in data.get('aliases',[])}:matches.append(data['asset_id'])
    if len(matches)!=1:raise ValueError('ALIAS_UNKNOWN_OR_AMBIGUOUS')
    return dict(asset_uuid=matches[0],ownership_granted=False)

def main(argv=None):
    import argparse,base64
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--root',required=True)
    p.add_argument('action',choices=['resolve','asset','objects','blocks','coverage','read-raw','read-text','xml-nodes'])
    p.add_argument('asset');p.add_argument('identifier',nargs='?');p.add_argument('--occurrence');p.add_argument('--owner')
    p.add_argument('--xml-type');p.add_argument('--after',default='');p.add_argument('--limit',type=int,default=25)
    args=p.parse_args(argv)
    if args.action=='resolve':result=resolve_alias(args.root,args.asset)
    else:
        with StagingScope(args.root,args.asset) as scope:
            if args.action=='asset':result=dict(verified=True,manifest=scope.manifest)
            elif args.action=='read-raw':
                data=scope.read_raw(args.identifier,args.occurrence,args.owner)
                result=dict(sha256=hashlib.sha256(data).hexdigest(),size_bytes=len(data),base64=base64.b64encode(data).decode())
            elif args.action=='read-text':result=scope.read_text_evidence(args.identifier,args.occurrence,args.owner)
            elif args.action=='xml-nodes':result=scope.list_nodes(args.xml_type,args.after,args.limit)
            elif args.action=='objects':
                result=[dict(object_id=oid,occurrence_id=occ,project_key=project,native_identity=o['identity_key'],name=o['name'],native_type=o['native_type'],
                    native_owner_id=o['controller_or_hmi_id'],native_software_id=o['software_instance_id'],native_status=o['native_payload'].get('status'),
                    know_how_protected=o['native_payload'].get('know_how_protected'),body_readability=o['native_payload'].get('body_readability'),
                    raw_evidence_count=len(o['raw_evidence'])) for oid,(occ,project,o) in scope.expected_objects.items()]
            elif args.action=='coverage':result=[json.loads(r[0]) for r in scope.c.execute('SELECT data_json FROM collection_coverage')]
            elif args.action=='blocks':
                result=[]
                for r in scope.c.execute('SELECT * FROM plc_blocks'):
                    checked=scope.read_text_evidence(r['node_id']);node=checked['node'];oid=r['object_id'];ref=r['ref_id']
                    if not node['is_block'] or r['block_instance_id']!=stable('block',oid,ref,node['selector']) or \
                        (r['name'],r['number'],r['language'],r['block_type'])!=(node['name'],node['number'],node['language'],node['block_type'] or node['xml_type']):raise ValueError('PLC_HEADER_DIFFERS_FROM_RAW')
                    result.append({k:r[k] for k in r.keys() if k!='data_json'})
    print(json.dumps(dict(asset_uuid=args.asset,result=result),ensure_ascii=True));return 0

if __name__=='__main__':
    try:raise SystemExit(main())
    except (ValueError,KeyError,OSError,sqlite3.Error) as exc:print('ERROR: '+str(exc));raise SystemExit(2)
