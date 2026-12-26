"""Owner-scoped projection, retaining native payloads and explicit unknowns."""
import json
from tia_occurrence import canonical,stable
from tia_raw import media_type,xml_nodes

def occurrence_id(c):return stable('occ',c['asset_uuid'],c['project_key'],c['source_descriptor_id'],c['source_container_manifest_sha256'])
def object_id(asset,occ,native):return stable('object',asset,occ,native)
def ref_id(asset,occ,native,ref):return stable('rawref',asset,occ,native,ref['bundle_relative_path'],ref['sha256'])
def component_id(asset,occ,owner):return stable('component',asset,occ,owner)
def program_id(asset,occ,owner,software):return stable('program',asset,occ,owner,software)

def project_tia(verified):
    c=verified.contract;asset=c['asset_uuid'];occ=occurrence_id(c);byid={o['identity_key']:o for o in c['objects']}
    legacy=verified.apis[0]['generation']=='13'
    components={};programs={};objects=[];refs=[];nodes=[];blocks=[]
    for obj in c['objects']:
        owner=obj['controller_or_hmi_id'];software=obj['software_instance_id'];cid=component_id(asset,occ,owner) if owner else None
        pid=program_id(asset,occ,owner,software) if owner and (software is not None or legacy) else None
        if owner:
            context=byid[owner]
            components[cid]=dict(component_id=cid,occurrence_id=occ,native_owner_id=owner,name=context['name'],native_type=context['native_type'],native_owner_path=context['native_owner_path'])
            if pid:
                programs[pid]=dict(program_instance_id=pid,component_id=cid,occurrence_id=occ,native_software_id=software,
                    context_kind='LegacyControllerTarget' if software is None else 'NativeSoftwareInstance')
        oid=object_id(asset,occ,obj['identity_key'])
        objects.append(dict(object_id=oid,occurrence_id=occ,project_key=c['project_key'],native_identity=obj['identity_key'],
            component_id=cid,program_instance_id=pid,native_owner_id=owner,native_software_id=software,
            name=obj['name'],native_type=obj['native_type'],native_owner_path=obj['native_owner_path'],native_payload=obj['native_payload'],
            status=obj['native_payload'].get('status','UNKNOWN'),physical_component_binding_inferred=False))
        for raw in obj['raw_evidence']:
            rid=ref_id(asset,occ,obj['identity_key'],raw)
            refs.append(dict(ref_id=rid,object_id=oid,occurrence_id=occ,project_key=c['project_key'],native_owner_id=owner,native_software_id=software,
                sha256=raw['sha256'],size_bytes=raw['size_bytes'],media_type=media_type(raw['bundle_relative_path']),origin=raw,evidence_class='DIRECT_NATIVE'))
            if media_type(raw['bundle_relative_path'])=='application/xml':
                for node in xml_nodes(verified.bundle.evidence(raw['bundle_relative_path'])):
                    nid=stable('xmlnode',rid,node['selector']);nodes.append(dict(node_id=nid,ref_id=rid,object_id=oid,occurrence_id=occ,**node))
                    if node['is_block']:
                        if node['name'] is not None and node['name']!=obj['name']:raise ValueError('PLC_XML_NATIVE_NAME_MISMATCH')
                        blocks.append(dict(block_instance_id=stable('block',oid,rid,node['selector']),object_id=oid,ref_id=rid,node_id=nid,
                            component_id=cid,program_instance_id=pid,occurrence_id=occ,name=node['name'],number=node['number'],
                            block_type=node['block_type'] or node['xml_type'],language=node['language'],semantic_body_validation=False))
        if len(nodes)>250000:raise ValueError('PROJECTION_ROW_BOUND')
    inventory=json.loads(verified.bundle.evidence(c['inventory_state']['bundle_relative_path']))
    coverage=dict(scope='SELECTED_ENVELOPE_OBJECTS_ONLY',all_project_api_coverage=False,status=c['status'],inventory_reference=c['inventory_state'],
        inventory_state=inventory,capability_reference='RC1_TIA_MODULE_CAPABILITY_CONTRACT',unknown_physical_bindings='UNKNOWN',
        objects=len(objects),direct_raw_references=len(refs),complete=False)
    return dict(asset_uuid=asset,occurrence_id=occ,project_key=c['project_key'],verified=verified,components=list(components.values()),
        programs=list(programs.values()),objects=objects,raw_references=refs,xml_nodes=nodes,plc_blocks=blocks,coverage=coverage)
