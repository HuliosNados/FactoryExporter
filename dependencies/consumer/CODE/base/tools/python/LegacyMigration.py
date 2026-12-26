#!/usr/bin/env python3
"""Create a separate controller-aware workspace from legacy evidence and explicit identity proof."""
from __future__ import annotations
import argparse
from collections import defaultdict
from datetime import datetime, timezone
import csv
import io
import json
from pathlib import Path
import shutil
import uuid

from pack_core import (read_csv, load_json, write_json, file_hash, logical_path, export_file, under,
                       parse_symbols, validate_awl, safe_child, text_auto)
from IdentitySnapshot import validate_snapshot, SNAPSHOT_FILES
from pack_core import write_json as _write_pack_json
from Step7RunSafety import require, identity, protected


# PowerShell 5.1 reads native JSON files with the system code page when no BOM exists.
def write_json(path, value):
    return _write_pack_json(path, value, ascii_only=True)


def utc():return datetime.now(timezone.utc).isoformat()


def csv16(path, rows, fields=()):
    keys=list(dict.fromkeys([*fields,*(k for row in rows for k in row)]))
    stream=io.StringIO(newline='');writer=csv.DictWriter(stream,keys,extrasaction='ignore')
    writer.writeheader();writer.writerows(rows);path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(stream.getvalue(),encoding='utf-16')


def unique_symbols(path):
    values=defaultdict(set)
    for row in parse_symbols(path) if path else []:values[row['symbol']].add(row['address_norm'])
    return {k:next(iter(v)) for k,v in values.items() if len(v)==1}


ROW_BINDING_FIELDS = ('MetadataRow','MetadataSha256','Block','ControllerId','ProgramInstanceId',
                      'MappingBasis','EvidenceFile','EvidenceSha256')
PROGRAM_BINDING_FIELDS = ('LegacyProjectPath','LegacyProgram','MetadataSha256','ControllerId',
                          'ProgramInstanceId','MappingBasis','EvidenceFile','EvidenceSha256')


def binding_rows(path, required, label):
    if not path:return []
    path=Path(path)
    require(path.is_file(),label+'_FILE_MISSING')
    text,_=text_auto(path);reader=csv.DictReader(io.StringIO(text,newline=''))
    fields=set(reader.fieldnames or ())
    require(set(required)<=fields,label+'_SCHEMA_MISMATCH: missing '+','.join(sorted(set(required)-fields)))
    return [{k:v or '' for k,v in row.items() if k is not None} for row in reader]


def program_binding_gate(binding, rows, capture, expected_project, meta_sha, row_maps):
    legacy_blocks=[identity(row)[2] for _,row in rows]
    legacy_counts=defaultdict(int)
    for block in legacy_blocks:legacy_counts[block]+=1
    pair=(binding.get('ControllerId',''),binding.get('ProgramInstanceId',''))
    programs=[p for p in capture['programs'] if (p.get('ControllerId',''),p.get('ProgramInstanceId',''))==pair]
    current_rows=[r for r in capture['blocks'] if identity(r)[:2]==pair]
    current_blocks=[identity(row)[2] for row in current_rows];current_counts=defaultdict(int)
    for block in current_blocks:current_counts[block]+=1
    duplicate_legacy=sorted(k for k,v in legacy_counts.items() if v!=1)
    duplicate_current=sorted(k for k,v in current_counts.items() if v!=1)
    missing=sorted(set(current_blocks)-set(legacy_blocks));extra=sorted(set(legacy_blocks)-set(current_blocks))
    proof=export_file(Path(capture['_legacy_root']),binding.get('EvidenceFile',''))
    conflict=False
    for ordinal,legacy_row in rows:
        mappings=row_maps.get(str(ordinal),[])
        if len(mappings)==1:
            row_mapping=mappings[0]
            row_proof=export_file(Path(capture['_legacy_root']),row_mapping.get('EvidenceFile',''))
            row_valid=(row_mapping.get('MetadataSha256')==meta_sha and row_mapping.get('Block')==legacy_row.get('Block') and
                       row_mapping.get('MappingBasis')=='REVIEWED_ROW_BINDING' and row_proof and
                       file_hash(row_proof)==row_mapping.get('EvidenceSha256'))
            if row_valid and (row_mapping.get('ControllerId',''),row_mapping.get('ProgramInstanceId',''))!=pair:
                conflict=True
    reason='PROGRAM_BINDING_ACCEPTED'
    checks=(
        (binding.get('MappingBasis')=='REVIEWED_PROGRAM_BINDING','PROGRAM_BINDING_BASIS_INVALID'),
        (binding.get('MetadataSha256')==meta_sha,'PROGRAM_BINDING_METADATA_HASH_MISMATCH'),
        (logical_path(binding.get('LegacyProjectPath',''))==logical_path(expected_project),'PROGRAM_BINDING_PROJECT_MISMATCH'),
        (binding.get('LegacyProgram','')==rows[0][1].get('Program',''),'PROGRAM_BINDING_LEGACY_PROGRAM_MISMATCH'),
        (bool(proof) and file_hash(proof)==binding.get('EvidenceSha256'),'PROGRAM_BINDING_PROOF_INVALID'),
        (len(programs)==1,'PROGRAM_BINDING_IDENTITY_PAIR_NOT_UNIQUE'),
        (not duplicate_legacy,'PROGRAM_BINDING_DUPLICATE_LEGACY_BLOCK'),
        (not duplicate_current,'PROGRAM_BINDING_DUPLICATE_CURRENT_BLOCK'),
        (not missing and not extra,'PROGRAM_BINDING_BLOCK_SET_MISMATCH'),
        (not conflict,'PROGRAM_BINDING_CONFLICTS_WITH_ROW_BINDING'))
    valid=True
    for ok,failure in checks:
        if not ok:valid=False;reason=failure;break
    owner=programs[0] if valid else {}
    if valid:
        owner_ok=(owner.get('ControllerId') and (owner.get('ProgramLogPath') or owner.get('ProgramGuid')) and
                  (owner.get('ModuleLogPath') or (str(owner.get('ModulePresent','')).lower()=='true' and owner.get('CpuIdentityKey'))))
        if not owner_ok:valid=False;reason='PROGRAM_BINDING_OWNER_EVIDENCE_INCOMPLETE';owner={}
    return dict(valid=valid,reason=reason,owner=owner,proof=str(proof) if proof else '',
        evidence_sha256=binding.get('EvidenceSha256',''),mapping_basis=binding.get('MappingBasis',''),
        legacy_count=len(legacy_blocks),current_count=len(current_blocks),missing=missing,extra=extra,
        duplicate_legacy=duplicate_legacy,duplicate_current=duplicate_current,
        controller_id=pair[0],program_instance_id=pair[1])


def plan(legacy, snapshot, identity_run, project_path='', mappings=None, program_bindings=None):
    legacy=Path(legacy).resolve()
    contexts={logical_path(o['ProjectPath']):o['ProjectPath'] for o in
              (load_json(legacy/name,{}) for name in ('STEP7_COM_TARGET.json','STEP7_HIERARCHY.json'))
              if isinstance(o,dict) and o.get('ProjectPath')}
    require(len(contexts)<=1,'LEGACY_PROJECT_CONTEXT_CONFLICT')
    require(project_path or contexts,'LEGACY_PROJECT_CONTEXT_REQUIRED: supply --project-path explicitly')
    if project_path and contexts:
        require(logical_path(project_path) in contexts,'LEGACY_PROJECT_CONTEXT_MISMATCH')
    expected_project=project_path or next(iter(contexts.values()))
    capture=validate_snapshot(snapshot,identity_run,expected_project)
    metadata=read_csv(legacy/'BLOCK_METADATA.csv');status=read_csv(legacy/'BLOCK_EXPORT_STATUS.csv')
    require((legacy/'BLOCK_METADATA.csv').is_file(),'LEGACY_METADATA_MISSING')
    meta_sha=file_hash(legacy/'BLOCK_METADATA.csv');decisions=[];maps=defaultdict(list)
    old_programs=read_csv(legacy/'STEP7_PROGRAM_INSTANCES.csv')
    for mapping in binding_rows(mappings,ROW_BINDING_FIELDS,'ROW_BINDING'):maps[mapping.get('MetadataRow','')].append(mapping)
    require(all(k.isdigit() and 1<=int(k)<=len(metadata) for k in maps), 'MAPPING_METADATA_ROW_OUT_OF_RANGE')
    legacy_programs=defaultdict(list)
    for ordinal,row in enumerate(metadata,1):legacy_programs[row.get('Program','')].append((ordinal,row))
    program_maps=defaultdict(list)
    for binding in binding_rows(program_bindings,PROGRAM_BINDING_FIELDS,'PROGRAM_BINDING'):
        program_maps[binding.get('LegacyProgram','')].append(binding)
    capture['_legacy_root']=str(legacy)
    program_gates={}
    for name,bindings in program_maps.items():
        if len(bindings)!=1:
            program_gates[name]=dict(valid=False,reason='DUPLICATE_PROGRAM_BINDING',owner={},proof='',
                evidence_sha256='',mapping_basis='',legacy_count=len(legacy_programs.get(name,[])),current_count=0,
                missing=[],extra=[],duplicate_legacy=[],duplicate_current=[],controller_id='',program_instance_id='')
        elif not legacy_programs.get(name):
            program_gates[name]=dict(valid=False,reason='PROGRAM_BINDING_LEGACY_PROGRAM_NOT_FOUND',owner={},proof='',
                evidence_sha256=bindings[0].get('EvidenceSha256',''),mapping_basis=bindings[0].get('MappingBasis',''),
                legacy_count=0,current_count=0,missing=[],extra=[],duplicate_legacy=[],duplicate_current=[],
                controller_id=bindings[0].get('ControllerId',''),program_instance_id=bindings[0].get('ProgramInstanceId',''))
        else:
            program_gates[name]=program_binding_gate(bindings[0],legacy_programs[name],capture,expected_project,meta_sha,maps)
    capture.pop('_legacy_root',None)
    inventory=defaultdict(list)
    for row in capture['blocks']:inventory[identity(row)].append(row)
    for ordinal,row in enumerate(metadata,1):
        candidates=[];method='';reason='NO_PRESERVED_PROGRAM_IDENTITY';proofs=[];mapping_basis='';evidence_sha='';m=maps.get(str(ordinal),[])
        if m:
            if len(m)!=1:reason='DUPLICATE_ROW_MAPPING'
            else:
                mapping=m[0];proof=export_file(legacy,mapping.get('EvidenceFile',''))
                valid=(mapping.get('MetadataSha256')==meta_sha and mapping.get('Block')==row.get('Block') and
                       mapping.get('MappingBasis')=='REVIEWED_ROW_BINDING' and proof and
                       file_hash(proof)==mapping.get('EvidenceSha256'))
                if valid:
                    candidates=[p for p in capture['programs'] if p.get('ControllerId')==mapping.get('ControllerId') and
                                p.get('ProgramInstanceId')==mapping.get('ProgramInstanceId')]
                    method='REVIEWED_ROW_BINDING';mapping_basis=method;evidence_sha=mapping.get('EvidenceSha256','');proofs.append(str(proof))
                else:reason='ROW_MAPPING_PROOF_INVALID'
        elif row.get('Program','') in program_gates:
            gate=program_gates[row.get('Program','')]
            if gate['valid']:
                candidates=[gate['owner']];method='REVIEWED_PROGRAM_BINDING_EXACT_BLOCK_SET'
                mapping_basis='REVIEWED_PROGRAM_BINDING';evidence_sha=gate['evidence_sha256'];proofs.append(gate['proof'])
            else:reason=gate['reason']
        elif row.get('ProgramGuid'):
            candidates=[p for p in capture['programs'] if p.get('ProgramGuid')==row['ProgramGuid']];method='PERSISTENT_ID'
        elif row.get('ProgramLogPath'):
            candidates=[p for p in capture['programs'] if logical_path(p.get('ProgramLogPath',''))==logical_path(row['ProgramLogPath'])]
            method='HIERARCHY_PATH'
        elif row.get('ControllerId') and row.get('ProgramInstanceId'):
            candidates=[p for p in capture['programs'] if p.get('ControllerId')==row['ControllerId'] and p.get('ProgramInstanceId')==row['ProgramInstanceId']]
            method='CAPTURED_ID_PAIR'
        owner=candidates[0] if len(candidates)==1 else {}
        if candidates and len(candidates)!=1:reason='PROGRAM_IDENTITY_NOT_UNIQUE'
        if owner and row.get('ControllerId') and row['ControllerId']!=owner.get('ControllerId'):
            old=[p for p in old_programs if p.get('ControllerId')==row['ControllerId'] and p.get('ProgramInstanceId')==row.get('ProgramInstanceId')]
            upgrade=(row['ControllerId'].startswith('c3_') and owner.get('ControllerId','').startswith('c4_') and
                     len(old)==1 and old[0].get('ModuleLogPath') and
                     logical_path(old[0]['ModuleLogPath'])==logical_path(owner.get('ModuleLogPath','')) and
                     logical_path(old[0].get('ProgramLogPath',''))==logical_path(owner.get('ProgramLogPath','')))
            if upgrade:method='HIERARCHY_PATH_V3_TO_V4'
            elif method!='REVIEWED_ROW_BINDING':owner={};reason='PRESERVED_CONTROLLER_CONFLICT'
        owner_ok=(owner.get('ControllerId') and (owner.get('ProgramLogPath') or owner.get('ProgramGuid')) and
                  (owner.get('ModuleLogPath') or (str(owner.get('ModulePresent','')).lower()=='true' and owner.get('CpuIdentityKey'))))
        current=inventory.get((owner.get('ControllerId',''),owner.get('ProgramInstanceId',''),identity(row)[2]),[]) if owner_ok else []
        if owner_ok and len(current)!=1:owner_ok=False;reason='BLOCK_NOT_UNIQUE_IN_IDENTITY_SNAPSHOT'
        matches=[s for s in status if identity(s)==identity(row) and
                 (row.get('ProgramInstanceId') or s.get('Program')==row.get('Program'))]
        st=matches[0] if len(matches)==1 else {}
        path=export_file(legacy,st.get('File',''))
        if m and len(m)==1 and m[0].get('SourceFile'):
            path=export_file(legacy,m[0]['SourceFile'])
            if not path or file_hash(path)!=m[0].get('SourceSha256'):
                owner_ok=False;reason='MAPPED_SOURCE_HASH_MISMATCH'
        if path is None:
            path=export_file(legacy,'source/'+row.get('Program','')+'/blocks/'+identity(row)[2]+'.awl')
        symbols=export_file(legacy,'source/'+row.get('Program','')+'/SYMBOL_TABLE.asc')
        if path:
            adjacent=path.parent.parent/'SYMBOL_TABLE.asc'
            if adjacent.is_file() and under(adjacent,legacy):symbols=adjacent
        valid=validate_awl(path,identity(row)[2],unique_symbols(symbols))['ok'] if path else False
        is_protected=protected(row) or protected(st) or (bool(current) and protected(current[0]))
        source_state='PROTECTED' if is_protected else 'SOURCE_VALID' if valid else 'MANUAL_REQUIRED' if st.get('Status','').startswith('MANUAL_REQUIRED') else 'TECHNICAL_UNRESOLVED'
        decisions.append(dict(metadata_row=ordinal,block=identity(row)[2],metadata=row,status=st,
            identity_state='PROVEN' if owner_ok else 'AMBIGUOUS',owner=owner if owner_ok else {},
            method=method if owner_ok else '',reason='UNIQUE_EVIDENCED_OWNER' if owner_ok else reason,
            mapping_basis=mapping_basis if owner_ok else '',binding_evidence_sha256=evidence_sha if owner_ok else '',
            program_set_proof=({k:gate[k] for k in ('legacy_count','current_count','missing','extra','duplicate_legacy','duplicate_current')}
                               if method=='REVIEWED_PROGRAM_BINDING_EXACT_BLOCK_SET' else {}),
            source_state=source_state,source_file=str(path) if path else '',source_sha256=file_hash(path) if path else '',
            symbol_file=str(symbols) if symbols else '',symbol_sha256=file_hash(symbols) if symbols else '',proofs=proofs))
    # Multiple old rows or one path cannot prove multiple distinct historical sources/instances.
    owners=defaultdict(list);paths=defaultdict(list)
    for d in decisions:
        if d['identity_state']=='PROVEN':owners[(*identity(d['owner'])[:2],d['block'])].append(d)
        if d['source_file']:paths[logical_path(d['source_file'])].append(d)
    for group in list(owners.values())+list(paths.values()):
        if len(group)>1:
            for d in group:
                d.update(identity_state='AMBIGUOUS',owner={},method='',reason='LEGACY_ROW_OR_SOURCE_COLLISION')
    return dict(mode='OFFLINE_LEGACY_MIGRATION_DRY_RUN',full_step7_exports=0,generate_source_calls=0,
        identity_run_id=identity_run,project_path=capture['marker']['ProjectPath'],legacy_root=str(legacy),
        metadata_sha256=meta_sha,program_bindings=program_gates,decisions=decisions,proven=sum(d['identity_state']=='PROVEN' for d in decisions),
        ambiguous=sum(d['identity_state']=='AMBIGUOUS' for d in decisions),
        technical_targets=sum(d['identity_state']=='PROVEN' and d['source_state']=='TECHNICAL_UNRESOLVED' for d in decisions)),capture


def migrate(legacy,snapshot,identity_run,out_dir,project_path='',mappings=None,program_bindings=None,dry_run=True):
    result,capture=plan(legacy,snapshot,identity_run,project_path,mappings,program_bindings)
    if dry_run:return result
    legacy=Path(legacy).resolve();destination=Path(out_dir).resolve();snapshot=Path(snapshot).resolve()
    require(not destination.exists(),'MIGRATION_OUTPUT_ALREADY_EXISTS')
    require(not under(destination,legacy) and not under(legacy,destination) and not under(destination,snapshot) and not under(snapshot,destination),'MIGRATION_OUTPUT_MUST_BE_SEPARATE')
    started=utc();run=uuid.uuid4().hex;stage=destination.with_name('.migration_'+run)
    stage.mkdir(parents=True)
    try:
        old=stage/'legacy_inputs';old.mkdir()
        for name in ('BLOCK_METADATA.csv','BLOCK_EXPORT_STATUS.csv','STEP7_PROGRAM_INSTANCES.csv','STEP7_HIERARCHY.json','STEP7_COM_TARGET.json'):
            if (legacy/name).is_file():shutil.copyfile(legacy/name,old/name)
        if (legacy/'source').is_dir():shutil.copytree(legacy/'source',stage/'source')
        snap=stage/'identity_snapshot';snap.mkdir()
        for name in (*SNAPSHOT_FILES,'STEP7_IDENTITY_COMPLETE.json'):shutil.copyfile(snapshot/name,snap/name)
        if mappings:shutil.copyfile(mappings,old/'MIGRATION_MAPPINGS.csv')
        if program_bindings:shutil.copyfile(program_bindings,old/'LEGACY_PROGRAM_BINDINGS.csv')
        programs=[]
        for raw in capture['programs']:
            p=dict(raw);cid=p.get('ControllerId') or 'unresolved_'+p['ProgramInstanceId']
            # IDs are path segments, never arbitrary locators from an input CSV.
            require(all(v and Path(v).name==v and '/' not in v and '\\' not in v and v not in ('.','..') for v in (cid,p['ProgramInstanceId'])),'UNSAFE_CAPTURED_ID')
            folder=destination/'source/controllers'/cid/'programs'/p['ProgramInstanceId']
            p.update(SourceDirectory=str(folder),SymbolFile=str(folder/'SYMBOL_TABLE.asc'))
            programs.append(p)
        program_map={(p.get('ControllerId',''),p['ProgramInstanceId']):p for p in programs}
        metadata=[];statuses=[];items=[];provenance=[];symbol_sources=defaultdict(set)
        for d in result['decisions']:
            row=dict(d['metadata']);status=dict(d['status']);row['LegacyMetadataRow']=str(d['metadata_row'])
            status.update(Project=row.get('Project',''),Program=row.get('Program',''),Block=d['block'],LegacyMetadataRow=str(d['metadata_row']))
            if d['identity_state']=='PROVEN':
                p=program_map[(d['owner']['ControllerId'],d['owner']['ProgramInstanceId'])]
                common={k:p.get(k,'') for k in ('ProgramIndex','ProgramInstanceId','ProgramLogPath','ControllerId','ControllerDisplay')}
                row.update(common);status.update(common)
                canonical=Path(p['SourceDirectory'])/'blocks'/(d['block']+'.awl')
                dest=stage/canonical.relative_to(destination);dest.parent.mkdir(parents=True,exist_ok=True)
                if d['source_file'] and d['source_state']=='SOURCE_VALID':
                    require(file_hash(Path(d['source_file']))==d['source_sha256'],'LEGACY_SOURCE_CHANGED_DURING_MIGRATION')
                    shutil.copyfile(d['source_file'],dest)
                if d['symbol_file']:symbol_sources[(p['ControllerId'],p['ProgramInstanceId'])].add((d['symbol_file'],d['symbol_sha256']))
                status.update(File=str(canonical),Language=row.get('Language',''),KnowHowProtection=row.get('KnowHowProtection',''))
                status['Status']={'SOURCE_VALID':'OK_MIGRATED_SOURCE','PROTECTED':'PROTECTED',
                                  'MANUAL_REQUIRED':status.get('Status','MANUAL_REQUIRED'),
                                  'TECHNICAL_UNRESOLVED':'MISSING_MIGRATED_SOURCE'}[d['source_state']]
                if d['source_state']=='TECHNICAL_UNRESOLVED':items.append(dict(status))
            else:
                # Remove unproven IDs: retain row and physical source in unresolved scope.
                for k in ('ControllerId','ProgramInstanceId','ProgramLogPath','ProgramGuid'):
                    row.pop(k,None);status.pop(k,None)
                if d['source_file']:
                    status['File']=str(destination/Path(d['source_file']).relative_to(legacy))
                status.setdefault('Status','UNRESOLVED_LEGACY_IDENTITY')
            metadata.append(row);statuses.append(status)
            proof_records=[]
            for proof_name in d['proofs']:
                proof=Path(proof_name);target=old/'proofs'/file_hash(proof);target.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(proof,target);proof_records.append(dict(file=target.relative_to(stage).as_posix(),sha256=file_hash(target)))
            provenance.append({k:v for k,v in d.items() if k not in ('metadata','status','owner','proofs')})
            provenance[-1].update(controller_id=d['owner'].get('ControllerId',''),program_instance_id=d['owner'].get('ProgramInstanceId',''),proofs=proof_records)
        for key,values in symbol_sources.items():
            hashes={sha for _,sha in values};require(len(hashes)==1,'MIGRATION_PROGRAM_SYMBOL_CONFLICT')
            source,sha=sorted(values)[0];require(file_hash(Path(source))==sha,'LEGACY_SYMBOLS_CHANGED_DURING_MIGRATION')
            target=stage/Path(program_map[key]['SymbolFile']).relative_to(destination);target.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(source,target)
        csv16(stage/'BLOCK_METADATA.csv',metadata,('Program','ControllerId','ProgramInstanceId','ProgramLogPath','Block'))
        csv16(stage/'BLOCK_EXPORT_STATUS.csv',statuses,('Project','Program','ControllerId','ProgramInstanceId','ProgramLogPath','Block','Language','Status','Bytes','KnowHowProtection','File','Message'))
        csv16(stage/'STEP7_PROGRAM_INSTANCES.csv',programs,('ControllerId','ProgramInstanceId','ProgramName'))
        known={identity(r) for r in metadata if all(identity(r))}
        inventory={identity(r) for r in capture['blocks']}
        complete=result['ambiguous']==0 and capture['hierarchy'].get('BlockInventoryComplete') is True and known==inventory
        write_json(stage/'STEP7_HIERARCHY.json',dict(capture['hierarchy'],Programs=programs,BlockInventoryComplete=complete,ExpectedUserBlocks=len(metadata),Mode='OFFLINE_LEGACY_MIGRATION'))
        report={k:v for k,v in result.items() if k!='decisions'}
        report.update(mode='OFFLINE_LEGACY_MIGRATION',run_id=run,provenance=provenance,plc_inventory_complete=complete)
        write_json(stage/'MIGRATION_REPORT.json',report)
        queue=dict(SchemaVersion=4,Origin='OFFLINE_LEGACY_MIGRATION',RunId=run,RunStartedUtc=started,GeneratedAt=utc(),
                   ProjectPath=result['project_path'],ProjectName=capture['marker'].get('ProjectName',''),
                   ProjectIndex=capture['hierarchy'].get('ProjectIndex',0),ProjectLogPath=capture['hierarchy'].get('ProjectLogPath',''),Items=items)
        write_json(stage/'STEP7_RECOVERY_QUEUE.json',queue)
        proof_names=['BLOCK_METADATA.csv','BLOCK_EXPORT_STATUS.csv','STEP7_PROGRAM_INSTANCES.csv','STEP7_HIERARCHY.json','MIGRATION_REPORT.json',
                     'legacy_inputs/BLOCK_METADATA.csv',*[p.relative_to(stage).as_posix() for p in snap.iterdir()]]
        proof_names.extend(p.relative_to(stage).as_posix() for p in old.rglob('*') if p.is_file())
        marker=dict(SchemaVersion=4,Mode='OFFLINE_LEGACY_MIGRATION',Completed=True,RunId=run,RunStartedUtc=started,CompletedAt=utc(),
            ProjectPath=result['project_path'],IdentityRunId=identity_run,FullStep7Exports=0,GenerateSourceCalls=0,
            InputHashes={name:file_hash(stage/name) for name in proof_names},RecoveryQueueSha256=file_hash(stage/'STEP7_RECOVERY_QUEUE.json'),RecoveryQueueCount=len(items))
        write_json(stage/'run_artifacts'/run/'STEP7_MIGRATION_COMPLETE.json',marker)
        write_json(stage/'STEP7_MIGRATION_COMPLETE.json',marker)
        require(file_hash(legacy/'BLOCK_METADATA.csv')==result['metadata_sha256'],'LEGACY_METADATA_CHANGED_DURING_MIGRATION')
        validate_snapshot(snapshot,identity_run,result['project_path'])
        stage.rename(destination)
        return dict(report,out_dir=str(destination),source_run_id=run,identity_run_id=identity_run)
    finally:
        if stage.exists():shutil.rmtree(stage)


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--legacy-dir',required=True);p.add_argument('--identity-dir',required=True)
    p.add_argument('--identity-run-id',required=True);p.add_argument('--out-dir');p.add_argument('--project-path',default='');p.add_argument('--mappings')
    p.add_argument('--program-bindings',help='reviewed program-level bindings with exact legacy/current block-set proof')
    p.add_argument('--apply',action='store_true');p.add_argument('--report');p.add_argument('--asset-id');p.add_argument('--project-key');a=p.parse_args(argv)
    require(not a.apply or a.out_dir,'APPLY_REQUIRES_SEPARATE_OUT_DIR')
    result=migrate(a.legacy_dir,a.identity_dir,a.identity_run_id,a.out_dir,a.project_path,a.mappings,a.program_bindings,not a.apply)
    if a.apply and a.asset_id and a.project_key:
        csv16(Path(a.out_dir)/'MIGRATED_STATE.csv',[dict(AssetId=a.asset_id,ProjectKey=a.project_key,ProjectType='STEP7_CLASSIC',
            ProjectPath=result['project_path'],LastExportPath=str(Path(a.out_dir).resolve()),LastStatus='OFFLINE_MIGRATED',
            AlgorithmRevision='STEP7_FAST_R13_STABLE_CLASSIFIED')])
    if a.report:
        dest=Path(a.report).resolve()
        require(not under(dest,Path(a.legacy_dir)) and not under(dest,Path(a.identity_dir)),'REPORT_CANNOT_OVERWRITE_INPUTS')
        write_json(dest,result)
    print(json.dumps(result,ensure_ascii=True,indent=2));return 0
if __name__=='__main__':
    try:raise SystemExit(main())
    except (ValueError,OSError,KeyError,TypeError) as e:print('FATAL_MIGRATION: '+str(e));raise SystemExit(20)
