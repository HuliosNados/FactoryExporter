"""Offline engineering-layer adapters. Explicit records + immutable evidence, no inferred owners."""
from __future__ import annotations
from collections import Counter, defaultdict
from pathlib import Path
from datetime import datetime
import csv
import io
import json
import sqlite3

from pack_core import (read_csv, load_json, safe_child, file_hash, text_auto, stable,
                       norm_address)

LAYERS = ('hmi', 'electrical', 'drive', 'runtime', 'service_graph')
PREFIX = {'hmi':'HMI_', 'electrical':'ELECTRICAL_', 'drive':'DRIVE_',
          'runtime':'RUNTIME_', 'service_graph':'SERVICE_GRAPH_'}
SCHEMAS = Path(__file__).resolve().parents[2] / 'machine_pack_templates/schemas'


def collect_layers(model):
    """Read normalized exports under assets/<asset>/layers; raw inputs never change."""
    root = model.assets / model.asset / 'layers'
    manifest_path = root / 'LAYERS.json'
    if not manifest_path.is_file():
        return
    manifest = load_json(manifest_path)
    if manifest.get('schema_version') != 1 or manifest.get('asset_id') != model.asset:
        raise ValueError('LAYER_MANIFEST_SCOPE_MISMATCH')
    seen = set()
    for layer, spec in manifest.get('layers', {}).items():
        if layer not in LAYERS:
            raise ValueError('UNKNOWN_ENGINEERING_LAYER: ' + layer)
        project = 'layer_' + layer
        model.projects.append(dict(project_key=project, project_type=layer.upper(), present=True,
                                   project_path='layers/LAYERS.json', content_id='', source_status='OFFLINE'))
        model.add_file(project, root, manifest_path)
        records, issues = [], []
        for table in spec.get('tables', []):
            name = table.get('schema', '')
            schema = SCHEMAS / (name + '.csv')
            if not name.startswith(PREFIX[layer]) or not schema.is_file() or schema.parent != SCHEMAS:
                raise ValueError('UNKNOWN_LAYER_TABLE: ' + name)
            source = safe_child(root, table['file'])
            if not source.is_file():
                issues.append('LAYER_TABLE_MISSING: ' + table['file']); continue
            source_key = model.add_file(project, root, source)
            # Support normalized CSV and JSON arrays. Both use the same strict row contract.
            rows = load_json(source) if source.suffix.lower() == '.json' else read_csv(source)
            if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
                raise ValueError('LAYER_TABLE_REQUIRES_RECORD_ARRAY')
            for ordinal, raw in enumerate(rows, 1):
                row = dict(raw)
                problems = []
                raw_id = str(row.get('entity_id', '')).strip()
                component = str(row.get('component_id', '')).strip()
                if not raw_id or not component:
                    problems.append('ENTITY_AND_COMPONENT_REQUIRED')
                if row.get('asset_id') != model.asset:
                    problems.append('ASSET_SCOPE_MISMATCH')
                confidence = row.get('confidence', '')
                if confidence not in ('VERIFIED', 'INFERRED', 'UNKNOWN'):
                    problems.append('CONFIDENCE_REQUIRED')
                identity = (layer, raw_id)
                if identity in seen:
                    raise ValueError('DUPLICATE_LAYER_ENTITY: ' + str(identity))
                seen.add(identity)
                proof = safe_child(root, str(row.get('evidence_locator', '')))
                proof_key = ''
                first, last = 0, 0
                if not proof.is_file() or not row.get('source_sha256') or file_hash(proof) != row.get('source_sha256'):
                    problems.append('EVIDENCE_HASH_MISMATCH_OR_MISSING')
                else:
                    proof_key = model.add_file(project, root, proof)
                    try:
                        line_count = len(text_auto(proof)[0].splitlines())
                        first, last = int(row.get('line_start') or 1), int(row.get('line_end') or line_count)
                        if not 1 <= first <= last <= line_count:
                            problems.append('EVIDENCE_RANGE_INVALID')
                    except (ValueError, UnicodeError):
                        problems.append('EVIDENCE_TEXT_REQUIRED')
                if layer == 'runtime':
                    value = row.get('captured_at') or row.get('event_time')
                    try:
                        stamp = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
                        if stamp.tzinfo is None: raise ValueError()
                    except ValueError:
                        problems.append('RUNTIME_CAPTURE_TIME_REQUIRED')
                    if not all(row.get(k) for k in ('acquisition_id', 'time_zone', 'engineering_revision_id')):
                        problems.append('RUNTIME_SNAPSHOT_PROVENANCE_REQUIRED')
                cid = stable('component', model.asset, layer, component)
                eid = stable('layer_entity', model.asset, layer, raw_id)
                rec = dict(layer=layer, table_name=name, entity_id=eid, component_id=cid,
                           program_instance_id='', project_key=project, raw_entity_id=raw_id,
                           raw_component_id=component, confidence=confidence,
                           source_key=source_key, source_row=ordinal, evidence_source_key=proof_key,
                           line_start=first, line_end=last, problems=problems, payload=row)
                records.append(rec)
                if problems:
                    issues.extend(problems)
                    model.gap('LAYER_RECORD_REJECTED', project, eid, '; '.join(problems), 'ERROR')
                    continue
                model.components.setdefault(cid, dict(component_id=cid, project_key=project,
                    kind=layer + '_component', display_name=component, station_id='', cpu_id='', role='',
                    identity_status='PROVEN', identity_quality='EXPLICIT_LAYER_SCOPE', provenance=source_key))
        model.layer_records.extend(records)
        expected = spec.get('expected_records')
        complete = (spec.get('inventory_complete') is True and type(expected) is int and
                    expected >= 0 and expected == len(records) and not issues and
                    (bool(spec.get('tables')) or spec.get('not_applicable') is True))
        model.layer_inventories[layer] = dict(complete=complete, expected_records=expected,
                    received_records=len(records), accepted_records=sum(not r['problems'] for r in records),
                    inventory_claim=spec.get('inventory_complete') is True, issues=sorted(set(issues)))
        if not complete:
            model.gap('LAYER_INVENTORY_INCOMPLETE', project, details=layer)


def build_layers(model, derived, packs_root=None):
    """Bind validated records to typed graph nodes using exact IDs in their own layer scope."""
    entities, links, rejected = [], [], []
    nodes = {n['id']: n for n in derived['graph_nodes']}
    edges = {e['id']: e for e in derived['graph_edges']}
    aliases = defaultdict(set)
    records = [r for r in model.layer_records if not r['problems']]
    evidence = derived['evidence']
    entity_by_id = {}
    for r in records:
        payload = r['payload']; layer = r['layer']; eid = r['entity_id']; cid = r['component_id']
        ev = stable('evidence', model.asset, model.revision, eid, r['evidence_source_key'], r['line_start'], r['line_end'])
        evidence.append(dict(evidence_id=ev, entity_id=eid, source_key=r['evidence_source_key'],
            line_start=r['line_start'], line_end=r['line_end'], source_sha256=model.files[r['evidence_source_key']]['sha256']))
        label = next((str(payload[k]) for k in ('tag_name','screen_name','alarm_text','object_name',
                     'designation','drive_object_name','parameter','event_type','entity_id') if payload.get(k)), eid)
        ent = {k:v for k,v in r.items() if k != 'problems'}
        ent.update(evidence_id=ev, label=label, binding_status='UNBOUND', mode='SAVED' if layer=='runtime' else 'OFFLINE')
        entities.append(ent); entity_by_id[eid] = ent
        nodes[eid] = dict(id=eid, kind=r['table_name'], label=label, component_id=cid, program_instance_id='', attributes=payload)
        aliases[(layer, r['raw_component_id'], 'entity_id', r['raw_entity_id'])].add(eid)
        # Only the owning table declares a typed alias; references never declare endpoints.
        own_fields = {'HMI_CONNECTIONS':'connection_id','HMI_TAGS':'tag_id','HMI_SCREENS':'screen_id',
            'HMI_OBJECTS':'object_id','HMI_SCRIPTS':'script_id','HMI_ALARMS':'alarm_id',
            'ELECTRICAL_DEVICES':'device_id','ELECTRICAL_TERMINALS':'terminal_id','ELECTRICAL_PAGES':'page_id',
            'ELECTRICAL_WIRES':'wire_id','DRIVE_OBJECTS':'drive_object_id','RUNTIME_STATES':'state_id'}
        field = own_fields.get(r['table_name'])
        if field and payload.get(field):
            scope = r['raw_component_id'] + ('/' + str(payload.get('screen_id','')) if field=='object_id' else '')
            aliases[(layer,scope,field,str(payload[field]))].add(eid)
    def link(src, relation, dst, rec):
        if not src or not dst: return
        source_node, target_node = nodes[src], nodes[dst]
        key = stable('edge', src, relation, dst, rec['evidence_id'])
        obj = dict(id=key, src=src, rel=relation, dst=dst, evidence_id=rec['evidence_id'],
            confidence=rec['confidence'], component_id=source_node['component_id'],
            target_component_id=target_node['component_id'])
        edges[key]=obj; links.append(dict(obj, layer=rec['layer']))
    def local(rec, field, value):
        if not value: return ''
        comp = rec['raw_component_id'] + ('/'+str(rec['payload'].get('screen_id','')) if field=='object_id' else '')
        hits=aliases[(rec['layer'],comp,field,str(value))]
        return next(iter(hits)) if len(hits)==1 else ''
    def plc(rec):
        p=rec['payload']; project=p.get('plc_project_key') or p.get('project_key')
        ctrl, raw_prog = p.get('plc_controller_id',''), p.get('plc_program_id','')
        explicit=bool(ctrl or raw_prog or p.get('program_instance_id') or p.get('plc_component_id'))
        owner=model._program_lookup.get((project, ctrl, raw_prog)) if ctrl and raw_prog else ''
        if not ctrl and not raw_prog and p.get('program_instance_id') in model.programs:
            candidate=model.programs[p['program_instance_id']]
            if candidate['component_id']==p.get('plc_component_id') and candidate['project_key']==project:
                owner=p['program_instance_id']
        elif owner and p.get('program_instance_id') and p['program_instance_id']!=owner:
            return ''
        indirect=''
        field='connection_id' if rec['table_name']=='HMI_TAGS' else 'trigger_tag_id' if rec['table_name']=='HMI_ALARMS' else 'tag_id' if rec['table_name'] in ('HMI_OBJECT_TAG_LINKS','HMI_SCRIPT_TAG_LINKS') else ''
        if field and p.get(field):
            alias='connection_id' if field=='connection_id' else 'tag_id'
            endpoint=local(rec,alias,p[field])
            if endpoint: indirect=plc(entity_by_id[endpoint])
            if explicit and indirect!=owner:return ''
            if not explicit:owner=indirect
        if owner and model.programs[owner]['identity_status']=='PROVEN': return owner
        return ''
    def ref(program, address):
        if not program or not address: return ''
        address=norm_address(str(address)); cid=model.programs[program]['component_id']
        rid=stable('reference',program,address)
        nodes.setdefault(rid,dict(id=rid,kind='REFERENCE',label=address,component_id=cid,program_instance_id=program))
        return rid
    for ent in entities:
        p=ent['payload']; name=ent['table_name']; eid=ent['entity_id']; problems=[]
        owner=plc(ent)
        if owner:
            ent['program_instance_id']=owner
            ent['plc_component_id']=model.programs[owner]['component_id']
            ent['binding_status']='PROVEN'
        plc_tables=('HMI_CONNECTIONS','HMI_TAGS','ELECTRICAL_PLC_IO_LINKS','DRIVE_PZD_MAPPING','DRIVE_PLC_LINKS')
        if name in plc_tables:
            address=p.get('plc_address') or p.get('io_address')
            target=owner if name=='HMI_CONNECTIONS' else ref(owner,address)
            if target:
                link(eid,'TARGETS_PROGRAM' if name=='HMI_CONNECTIONS' else 'PLC_BINDING',target,ent)
            else: problems.append('PLC_ENDPOINT_UNRESOLVED')
        relations=[]
        if name=='HMI_OBJECTS': relations=[('screen_id',p.get('screen_id'),'HAS_OBJECT',True)]
        elif name=='HMI_EVENTS': relations=[('object_id',p.get('object_id'),'HAS_EVENT',True)]
        elif name=='HMI_OBJECT_TAG_LINKS': relations=[('object_id',p.get('object_id'),'HAS_BINDING',True),('tag_id',p.get('tag_id'),'USES_TAG',False)]
        elif name=='HMI_SCRIPT_TAG_LINKS': relations=[('script_id',p.get('script_id'),'HAS_TAG_ACCESS',True),('tag_id',p.get('tag_id'),'USES_TAG',False)]
        elif name=='HMI_ALARMS': relations=[('tag_id',p.get('trigger_tag_id'),'TRIGGERED_BY',False)]
        elif name=='HMI_NAVIGATION': relations=[('screen_id',p.get('source_screen_id'),'HAS_NAVIGATION',True),('screen_id',p.get('target_screen_id'),'NAVIGATES_TO',False)]
        elif name=='ELECTRICAL_TERMINALS': relations=[('device_id',p.get('device_id'),'HAS_TERMINAL',True)]
        elif name in ('ELECTRICAL_PLC_IO_LINKS','ELECTRICAL_PLC_IO'):
            relations=[('terminal_id',p.get('terminal_id'),'IO_TERMINAL',False),('device_id',p.get('device_id'),'IO_DEVICE',False)]
        elif name in ('DRIVE_PARAMETERS','DRIVE_PZD_MAPPING','DRIVE_PLC_LINKS','DRIVE_BICO_DCC_LINKS'):
            relations=[('drive_object_id',p.get('drive_object_id'),'CONFIGURES',False)]
        for field,value,relation,inverse in relations:
            if not value: continue
            endpoint=local(ent,field,value)
            if endpoint: link(endpoint if inverse else eid,relation,eid if inverse else endpoint,ent)
            else: problems.append('LOCAL_ENDPOINT_UNRESOLVED: '+field+'='+str(value))
        if name=='ELECTRICAL_WIRES':
            for field in ('from_ref','to_ref'):
                val=p.get(field)
                endpoint=local(ent,'terminal_id',val) or local(ent,'device_id',val) or local(ent,'entity_id',val)
                if endpoint: link(eid,'WIRE_ENDPOINT',endpoint,ent)
                else: problems.append('WIRE_ENDPOINT_UNRESOLVED: '+str(val))
        if name in ('ELECTRICAL_TOPOLOGY_EDGES','ELECTRICAL_CROSS_REFS'):
            fields=('from_id','to_id') if name=='ELECTRICAL_TOPOLOGY_EDGES' else ('from_entity','to_entity')
            endpoints=[]
            for field in fields:
                val=p.get(field)
                endpoints.append(local(ent,'entity_id',val) or local(ent,'terminal_id',val) or local(ent,'device_id',val))
            if all(endpoints): link(endpoints[0],p.get('edge_type') or 'CROSS_REFERENCE',endpoints[1],ent)
            else: problems.append('ELECTRICAL_ENDPOINT_UNRESOLVED')
        if name=='DRIVE_TOPOLOGY':
            endpoints=[stable('component',model.asset,'drive',p.get(field,'')) for field in ('from_component_id','to_component_id')]
            if all(e in nodes for e in endpoints): link(endpoints[0],'DRIVE_TOPOLOGY',endpoints[1],ent)
            else: problems.append('DRIVE_COMPONENT_UNRESOLVED')
        if name in ('DRIVE_BICO_DCC_LINKS','DRIVE_DCC_LINKS'):
            drive=local(ent,'drive_object_id',p.get('drive_object_id'))
            if drive and p.get('source_ref') and p.get('target_ref'):
                ends=[]
                for field in ('source_ref','target_ref'):
                    rid=stable('drive_ref',drive,p[field]); ends.append(rid)
                    nodes.setdefault(rid,dict(id=rid,kind='DRIVE_REFERENCE',label=p[field],component_id=ent['component_id'],program_instance_id=''))
                    link(drive,'DECLARES',rid,ent)
                link(ends[0],'DCC' if p.get('link_type','').upper()=='DCC' else 'BICO',ends[1],ent)
            else: problems.append('DRIVE_ENDPOINT_UNRESOLVED')
        if ent['layer']=='runtime':
            target=p.get('target_entity_id','')
            if target not in nodes: target=ref(owner,p.get('plc_address'))
            historical=False
            try:
                if packs_root and target:
                    revision=safe_child(Path(packs_root)/model.asset/'revisions',p['engineering_revision_id'])
                    index=revision/'index.sqlite'
                    if index.is_file():
                        connection=sqlite3.connect(index.resolve().as_uri()+'?mode=ro',uri=True)
                        try:
                            historical=bool(connection.execute('SELECT 1 FROM graph_nodes WHERE id=?',(target,)).fetchone()) and connection.execute("SELECT value FROM metadata WHERE key='asset_id'").fetchone()[0]==model.asset
                        finally:connection.close()
            except (ValueError,OSError,sqlite3.Error):
                historical=False
            if target and historical: link(eid,'SAVED_OBSERVATION',target,ent)
            else: problems.append('RUNTIME_TARGET_OR_ENGINEERING_REVISION_UNRESOLVED')
        if ent['layer']=='service_graph':
            ends=[]
            for field in ('from_entity','to_entity'):
                value=p.get(field,'')
                endpoint=value if value in nodes else ''
                # Cross-layer raw references use explicit layer, component and entity IDs.
                if not endpoint:
                    prefix='from' if field=='from_entity' else 'to'
                    hit=aliases[(p.get(prefix+'_layer',''),p.get(prefix+'_component_id',''),'entity_id',value)]
                    endpoint=next(iter(hit)) if len(hit)==1 else ''
                ends.append(endpoint)
            if all(ends) and p.get('relation'): link(ends[0],p['relation'],ends[1],ent)
            else: problems.append('SERVICE_ENDPOINT_UNRESOLVED')
        if problems:
            ent['binding_status']='PARTIAL' if owner else 'UNRESOLVED'
            model.gap('LAYER_LINK_UNRESOLVED',ent['project_key'],eid,'; '.join(problems))
        ent['binding_issues']=problems
    for r in model.layer_records:
        if r['problems']: rejected.append(r)
    derived.update(engineering_entities=entities, engineering_links=links, engineering_rejected=rejected,
                   graph_nodes=list(nodes.values()), graph_edges=list(edges.values()))
    return derived
