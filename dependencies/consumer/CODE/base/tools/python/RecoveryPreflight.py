#!/usr/bin/env python3
"""Mandatory offline gate for phase-2 recovery; never invokes Siemens or phase 1."""
from __future__ import annotations
import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from pack_core import read_csv, load_json, export_file, logical_path, validate_awl, file_hash, digest, write_json, parse_symbols, under
from Step7RunSafety import recovery_plan


def report(root, source_run_id='', probe_controller_id='', probe_program_instance_id='', probe_block='', probe_program='', selection_file=''):
    meta = read_csv(root / 'BLOCK_METADATA.csv')
    statuses = read_csv(root / 'BLOCK_EXPORT_STATUS.csv')
    programs = read_csv(root / 'STEP7_PROGRAM_INSTANCES.csv')
    queue = load_json(root / 'STEP7_RECOVERY_QUEUE.json', {})
    if not isinstance(queue, dict):
        queue = {}
    errors, plan = [], []
    safety = recovery_plan(root, source_run_id, probe_controller_id, probe_program_instance_id, probe_block, probe_program, selection_file)
    if not safety['allowed']:
        errors.append({'reason': safety['reason']})
    by_program, by_status, by_block = defaultdict(list), defaultdict(list), defaultdict(list)
    paths = defaultdict(set)
    for p in programs:
        by_program[(p.get('ControllerId', ''), p.get('ProgramInstanceId', ''))].append(p)
    key = lambda row: ((row.get('ControllerId', ''), row.get('ProgramInstanceId', '')), row.get('Block', '').upper())
    for m in meta:
        by_block[key(m)].append(m)
    for s in statuses:
        by_status[key(s)].append(s)
        if s.get('File'):
            paths[logical_path(s['File'])].add(key(s))
    from machine_model import MachineModel
    model = MachineModel('preflight', [dict(ProjectKey='preflight', ProjectType='STEP7_CLASSIC',
                         LastExportPath=str(root))], root.parent, root)
    coverage = model.coverage
    for item in safety.get('selected_items', queue.get('Items', [])):
        k = key(item)
        p = by_program.get(k[0], [])
        m = by_block.get(k, [])
        reason = []
        if not all(k[0]) or len(p) != 1 or len(m) != 1:
            reason.append('PROGRAM_INSTANCE_NOT_UNIQUE')
        else:
            p, m = p[0], m[0]
            if not p.get('ControllerId') or p['ControllerId'] != item.get('ControllerId') or m.get('ControllerId') != p['ControllerId']:
                reason.append('CONTROLLER_IDENTITY_UNPROVEN')
            if not (p.get('ModuleLogPath') or (p.get('ModulePresent', '').lower() == 'true' and p.get('CpuIdentityKey'))):
                reason.append('CONTROLLER_PROVENANCE_MISSING')
            if item.get('ProgramLogPath') and logical_path(item['ProgramLogPath']) != logical_path(p.get('ProgramLogPath', '')):
                reason.append('PROGRAM_LOGPATH_MISMATCH')
            if m.get('KnowHowProtection', '').lower() == 'true' or m.get('IsEncrypted', '').lower() == 'true' or m.get('Language', '').upper().startswith('F-'):
                reason.append('PROTECTED_TARGET')
            actual = Path(item.get('File', ''))
            expected = Path(p.get('SourceDirectory', '')) / 'blocks' / (k[1] + '.awl')
            if not actual.is_absolute() or actual.resolve() != expected.resolve() or not under(actual, root):
                reason.append('CANONICAL_PATH_IDENTITY_MISMATCH')
        if len(paths.get(logical_path(item.get('File', '')), set())) > 1:
            reason.append('SOURCE_PATH_COLLISION')
        entry = {'program_instance_id': item.get('ProgramInstanceId', ''), 'block': k[1], 'controller_id': item.get('ControllerId', ''),
                 'file': item.get('File', ''), 'allowed': not reason, 'reasons': reason}
        plan.append(entry)
        errors.extend({'target': k, 'reason': r} for r in reason)
    if queue.get('Items') and not meta:
        errors.append({'reason': 'BLOCK_METADATA_MISSING'})
    signature = []
    for name in ('BLOCK_METADATA.csv', 'BLOCK_EXPORT_STATUS.csv', 'STEP7_PROGRAM_INSTANCES.csv', 'STEP7_RECOVERY_QUEUE.json'):
        p = root / name
        signature.append((name, file_hash(p) if p.is_file() else 'MISSING'))
    return dict(schema_version=3, mode='OFFLINE_TARGETED_DRY_RUN', allowed=not errors,
                machine=str(root), project=queue.get('ProjectName', ''), controllers_detected=len({p.get('ControllerId') for p in programs if p.get('ControllerId')}),
                programs_per_plc=dict(Counter(p.get('ControllerId', 'UNKNOWN') for p in programs)),
                expected_blocks=len(meta), physical_source=coverage['physical_source_valid'], protected=coverage['protected'],
                manual_required=coverage['manual_required'], technical_unresolved=coverage['technical_unresolved'],
                identity_ambiguities=coverage['identity_ambiguous'], path_collisions=sum(len(v) > 1 for v in paths.values()),
                coverage=coverage, full_step7_exports=0, input_signature=digest(json.dumps(signature).encode('utf-8')),
                targets=plan, errors=errors, source_run_id=source_run_id, run_safety=safety,
                probe_candidates=safety['probe_candidates'])


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--out-dir', required=True)
    p.add_argument('--report')
    p.add_argument('--source-run-id', required=True)
    p.add_argument('--selection-file', default='')
    p.add_argument('--probe-controller-id', default='')
    p.add_argument('--probe-program-instance-id', default='')
    p.add_argument('--probe-block', default='')
    p.add_argument('--probe-program', default='')
    args = p.parse_args(argv)
    root = Path(args.out_dir).resolve()
    result = report(root, args.source_run_id, args.probe_controller_id, args.probe_program_instance_id, args.probe_block, args.probe_program, args.selection_file)
    if args.report:
        dest = Path(args.report).resolve()
        if dest.name != 'STEP7_TARGETED_DRY_RUN.json' or dest.parent != root:
            raise ValueError('Report destination must be OutDir/STEP7_TARGETED_DRY_RUN.json')
        write_json(dest, result)
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 0 if result['allowed'] else 20

if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as exc:
        print('FATAL_TARGETED_PREFLIGHT: ' + str(exc), file=sys.stderr)
        raise SystemExit(20)
