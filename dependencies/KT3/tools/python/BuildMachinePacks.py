#!/usr/bin/env python3
"""Build and publish immutable, controller-scoped Machine Packs without Siemens."""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import sqlite3
import sys
import uuid
from collections import Counter, defaultdict
from pathlib import Path

from pack_core import *
from machine_model import MachineModel
from plc_evidence import build_evidence
from layer_evidence import build_layers
from PhysicalAssetBoundary import (plan_machine_pack_boundary, assert_group_ownership, identity_context)

# Explicit indexed fields; complete records are also retained in row_json.
TABLES = {
    'projects': ('project_key', 'project_key project_type project_path content_id source_status'),
    'stations': ('station_id', 'station_id project_key station_name station_identity_raw provenance'),
    'cpus': ('cpu_id', 'cpu_id project_key station_id cpu_name cpu_identity_raw order_number provenance'),
    'components': ('component_id', 'component_id project_key station_id cpu_id kind display_name label role identity_status identity_quality provenance'),
    'plc_programs': ('program_instance_id', 'program_instance_id component_id project_key program_name program_log_path identity_status source_program_id provenance'),
    'plc_blocks': ('block_instance_id', 'block_instance_id component_id program_instance_id project_key station_id cpu_id block block_type block_number classification source_state identity_state identity_status physical_status source_key source_sha256 metadata_row comment'),
    'sources': ('source_key', 'source_key project_key relative_path sha256 bytes object_locator original_locator'),
    'evidence': ('evidence_id', 'evidence_id entity_id source_key line_start line_end source_sha256'),
    'source_networks': ('network_id', 'network_id block_instance_id component_id program_instance_id block network title text line_start line_end evidence_id'),
    'call_edges': ('call_id', 'call_id component_id program_instance_id caller_block_instance_id caller network call_type target target_block_instance_id resolution line evidence_id'),
    'plc_xrefs': ('xref_id', 'xref_id component_id program_instance_id block_instance_id block network reference access resolution reason line evidence_id'),
    'plc_symbols': ('symbol_id', 'symbol_id component_id program_instance_id symbol address address_norm datatype comment line evidence_id'),
    'graph_nodes': ('id', 'id kind label component_id program_instance_id'),
    'graph_edges': ('id', 'id src rel dst component_id target_component_id evidence_id confidence'),
    'cross_cpu_links': ('transfer_id', 'transfer_id source_component_id target_component_id source_program_instance_id target_program_instance_id source_address target_address evidence_id confidence'),
    'engineering_entities': ('entity_id', 'entity_id layer table_name component_id program_instance_id plc_component_id label confidence binding_status evidence_id source_key source_row'),
    'engineering_links': ('id', 'id layer src rel dst component_id target_component_id evidence_id confidence'),
    'gaps': ('gap_id', 'gap_id code severity project_key entity_id details'),
}
INT_FIELDS = {'bytes', 'line', 'line_start', 'line_end', 'network', 'block_number', 'metadata_row', 'source_row'}
FOREIGN = {
    'engineering_entities': [('component_id','components','component_id'), ('evidence_id','evidence','evidence_id')],
    'engineering_links': [('src','graph_nodes','id'), ('dst','graph_nodes','id'), ('evidence_id','evidence','evidence_id')],
    'stations': [('project_key', 'projects', 'project_key')],
    'cpus': [('project_key', 'projects', 'project_key')],
    'components': [('project_key', 'projects', 'project_key')],
    'plc_programs': [('component_id', 'components', 'component_id')],
    'plc_blocks': [('program_instance_id', 'plc_programs', 'program_instance_id'), ('component_id', 'components', 'component_id')],
    'evidence': [('source_key', 'sources', 'source_key')],
    'source_networks': [('block_instance_id', 'plc_blocks', 'block_instance_id'), ('evidence_id', 'evidence', 'evidence_id')],
    'call_edges': [('caller_block_instance_id', 'plc_blocks', 'block_instance_id'), ('evidence_id', 'evidence', 'evidence_id')],
    'plc_xrefs': [('block_instance_id', 'plc_blocks', 'block_instance_id'), ('evidence_id', 'evidence', 'evidence_id')],
    'plc_symbols': [('program_instance_id', 'plc_programs', 'program_instance_id'), ('evidence_id', 'evidence', 'evidence_id')],
    'graph_edges': [('src', 'graph_nodes', 'id'), ('dst', 'graph_nodes', 'id')],
    'cross_cpu_links': [('source_component_id', 'components', 'component_id'), ('target_component_id', 'components', 'component_id'), ('evidence_id', 'evidence', 'evidence_id')],
}


def public(row):
    return {k: v for k, v in row.items() if not k.startswith('_')}


def keep_source_objects(model, packs):
    for key, source in model.files.items():
        sha = source['sha256']
        if file_hash(Path(source['_path'])) != sha:
            raise ValueError('SOURCE_CHANGED_DURING_BUILD: ' + source['_path'])
        target = packs / 'source_objects' / sha[:2] / sha
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            if file_hash(target) != sha:
                raise ValueError('SOURCE_OBJECT_CORRUPTED: ' + str(target))
        else:
            temp = target.with_name(target.name + '.' + uuid.uuid4().hex + '.tmp')
            try:
                shutil.copyfile(source['_path'], temp)
                if file_hash(temp) != sha:
                    raise ValueError('SOURCE_CHANGED_DURING_BUILD: ' + source['_path'])
                temp.replace(target)
            finally:
                temp.unlink(missing_ok=True)
        source['object_locator'] = target.relative_to(packs).as_posix()
        source['source_key'] = key
    # Parse exclusively from retained bytes, never a mutable canonical pointer.
    for b in model.blocks:
        if b['source_key']:
            b['_source_path'] = str(packs / model.files[b['source_key']]['object_locator'])
    for p in model.programs.values():
        if p['symbol_source_key']:
            p['_symbols'] = parse_symbols(packs / model.files[p['symbol_source_key']]['object_locator'])


def labels(model, asset_dir):
    registry = load_json(asset_dir / 'IDENTITY_REGISTRY.json', {'components': {}, 'next_plc': 1})
    for cid, c in sorted(model.components.items()):
        if c['kind'] != 'plc_controller':
            c['label'] = 'UNRESOLVED' if c['kind']=='plc_scope_unresolved' else c['display_name']
            continue
        if cid not in registry['components']:
            registry['components'][cid] = 'PLC_%02d' % registry['next_plc']
            registry['next_plc'] += 1
        c['label'] = registry['components'][cid]
    return registry


def build_index(path, model, derived):
    connection = sqlite3.connect(path)
    try:
        connection.execute('PRAGMA foreign_keys=ON')
        connection.execute('CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT)')
        connection.executemany('INSERT INTO metadata VALUES(?,?)', [('asset_id', model.asset), ('revision_id', model.revision),
                            ('builder_version', VERSION), ('input_digest', model.input_digest), ('mode', 'OFFLINE')])
        for name, (primary, fields) in TABLES.items():
            columns = [field + (' INTEGER' if field in INT_FIELDS else ' TEXT') + (' PRIMARY KEY' if field == primary else '') for field in fields.split()]
            columns.append('row_json TEXT NOT NULL')
            columns.extend('FOREIGN KEY(%s) REFERENCES %s(%s)' % item for item in FOREIGN.get(name, []))
            connection.execute('CREATE TABLE ' + name + '(' + ','.join(columns) + ')')
        connection.executescript('''
        CREATE INDEX block_scope ON plc_blocks(component_id,program_instance_id,block);
        CREATE INDEX reference_scope ON plc_xrefs(component_id,program_instance_id,reference,access);
        CREATE INDEX source_scope ON source_networks(component_id,program_instance_id,block,network);
        CREATE INDEX edge_src ON graph_edges(src,rel);
        CREATE INDEX edge_dst ON graph_edges(dst,rel);
        CREATE UNIQUE INDEX unique_proven_block ON plc_blocks(program_instance_id,block) WHERE identity_status='PROVEN';
        CREATE VIRTUAL TABLE search_fts USING fts5(component_id UNINDEXED,program_instance_id UNINDEXED,entity_id UNINDEXED,evidence_id UNINDEXED,title,text, tokenize='unicode61');
        ''')
        stations, cpus = {}, {}
        for c in model.components.values():
            if c['station_id']:
                stations[c['station_id']] = c
            if c['cpu_id']:
                cpus[c['cpu_id']] = c
        data = {'projects': model.projects, 'stations': list(stations.values()), 'cpus': list(cpus.values()),
                'components': list(model.components.values()), 'plc_programs': list(model.programs.values()),
                'plc_blocks': model.blocks, 'sources': list(model.files.values()), 'gaps': [],
                'source_networks': derived['networks'], 'call_edges': derived['calls'], 'plc_xrefs': derived['xrefs'],
                'plc_symbols': derived['symbols'], 'evidence': derived['evidence'],
                'graph_nodes': derived['graph_nodes'], 'graph_edges': derived['graph_edges'],
                'cross_cpu_links': derived['cross_cpu_links'],
                'engineering_entities': derived['engineering_entities'], 'engineering_links': derived['engineering_links']}
        for i, g in enumerate(model.gaps):
            data['gaps'].append(dict(g, gap_id=stable('gap', model.asset, model.revision, i, g)))
        for name, (_, fields) in TABLES.items():
            columns = fields.split()
            sql = 'INSERT INTO ' + name + '(' + ','.join(columns + ['row_json']) + ') VALUES(' + ','.join('?' for _ in range(len(columns) + 1)) + ')'
            for row in data[name]:
                vals = [row.get(k) for k in columns]
                connection.execute(sql, vals + [json.dumps(public(row), ensure_ascii=False, sort_keys=True)])
        for row in derived['networks']:
            connection.execute('INSERT INTO search_fts VALUES(?,?,?,?,?,?)', (row['component_id'], row['program_instance_id'], row['network_id'], row['evidence_id'], row['block'] + ' ' + row['title'], row['text']))
        for row in derived['symbols']:
            connection.execute('INSERT INTO search_fts VALUES(?,?,?,?,?,?)', (row['component_id'], row['program_instance_id'], row['symbol_id'], row['evidence_id'], row['symbol'] + ' ' + row['address_norm'], row['comment']))
        for row in derived['engineering_entities']:
            payload = json.dumps(row['payload'], ensure_ascii=False)
            connection.execute('INSERT INTO search_fts VALUES(?,?,?,?,?,?)', (row['component_id'],row['program_instance_id'],row['entity_id'],row['evidence_id'],row['label'],payload))
            if row.get('plc_component_id'):
                connection.execute('INSERT INTO search_fts VALUES(?,?,?,?,?,?)', (row['plc_component_id'],row['program_instance_id'],row['entity_id'],row['evidence_id'],row['label'],payload))
        if connection.execute('PRAGMA foreign_key_check').fetchall():
            raise ValueError('FOREIGN_KEY_CHECK_FAILED')
        if connection.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('SQLITE_INTEGRITY_FAILED')
        connection.commit()
        return {name: len(items) for name, items in data.items()}
    finally:
        connection.close()


def output_csv(path, rows, fields):
    out = []
    for row in rows:
        out.append({k: json.dumps(v, ensure_ascii=False, sort_keys=True) if isinstance(v, (dict, list)) else v for k, v in public(row).items()})
    additional = sorted({k for row in out for k in row} - set(fields))
    write_csv(path, out, fields + additional)


def publish_migration_provenance(stage, model):
    index = []
    for record in model.migration_provenance:
        project = record['project_key']
        base = stage / 'validation/provenance' / project
        artifacts = []
        for item in record['files']:
            source = Path(item['_path'])
            if file_hash(source) != item['sha256']:
                raise ValueError('MIGRATION_PROVENANCE_CHANGED_DURING_BUILD: ' + str(source))
            target = safe_child(base, item['target'])
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            if file_hash(target) != item['sha256']:
                raise ValueError('MIGRATION_PROVENANCE_COPY_HASH_MISMATCH: ' + str(target))
            artifacts.append(dict(role=item['role'],
                path=target.relative_to(stage).as_posix(), sha256=item['sha256']))
        index.append(dict(project_key=project, status=record['status'],
                          migration_run_id=record.get('migration_run_id', ''),
                          identity_run_id=record.get('identity_run_id', ''),
                          problems=record.get('problems', []), artifacts=artifacts,
                          binding_count=len(record.get('bindings', []))))
    write_json(stage / 'validation/provenance/PROVENANCE_INDEX.json',
               {'builder_version': VERSION, 'projects': index})
    return index


def valid_existing(revision_dir, packs, model):
    manifest = load_json(revision_dir / 'manifest.json', {})
    if manifest.get('input_digest') != model.input_digest or manifest.get('builder_version') != VERSION:
        return False
    for path, sha in manifest.get('artifact_hashes', {}).items():
        p = safe_child(revision_dir, path)
        if not p.is_file() or file_hash(p) != sha:
            return False
    if not manifest.get('artifact_hashes'):
        return False
    for src in manifest.get('sources', []):
        p = safe_child(packs, src['object_locator'])
        if not p.is_file() or file_hash(p) != src['sha256']:
            return False
    return True


def build_asset(asset_id, rows, factory_export, assets_root, packs_root, aliases, model=None,
                ownership_bindings=None, asset_meta=None, identity_ctx=None):
    if ownership_bindings is not None:
        assert_group_ownership(asset_id, rows, ownership_bindings)
    model = model or MachineModel(asset_id, rows, factory_export, assets_root, aliases.get(asset_id, []), packs_root,
                                  identity_context=identity_ctx)
    asset_dir = packs_root / asset_id
    revisions = asset_dir / 'revisions'
    target = revisions / model.revision
    asset_dir.mkdir(parents=True, exist_ok=True)
    registry = labels(model, asset_dir)
    reused = valid_existing(target, packs_root, model)
    if not reused:
        stage = revisions / ('.stage_' + uuid.uuid4().hex)
        stage.mkdir(parents=True)
        try:
            keep_source_objects(model, packs_root)
            derived = build_layers(model, build_evidence(model), packs_root)
            model.coverage["layer_binding_unresolved"] = sum(bool(r["binding_issues"]) for r in derived["engineering_entities"])
            counts = build_index(stage / 'index.sqlite', model, derived)
            # CSV and SQLite use the same records, including network R/W semantics.
            output_csv(stage / 'plc/COMPONENTS.csv', list(model.components.values()), TABLES['components'][1].split())
            output_csv(stage / 'plc/PROGRAMS.csv', list(model.programs.values()), TABLES['plc_programs'][1].split())
            output_csv(stage / 'plc/BLOCKS.csv', model.blocks, TABLES['plc_blocks'][1].split())
            for layer, table in [('networks', 'source_networks'), ('calls', 'call_edges'), ('xrefs', 'plc_xrefs'), ('symbols', 'plc_symbols'), ('graph_nodes', 'graph_nodes'), ('graph_edges', 'graph_edges'), ('cross_cpu_links', 'cross_cpu_links')]:
                output_csv(stage / 'plc' / (layer.upper() + '.csv'), derived[layer], TABLES[table][1].split())
            output_csv(stage / 'validation/GAPS.csv', model.gaps, ['code', 'severity', 'project_key', 'entity_id', 'details'])
            output_csv(stage / 'validation/MIGRATION_BINDINGS.csv', model.bindings,
                       ['project_key', 'LegacyProjectPath', 'LegacyProgram', 'ControllerId',
                        'ProgramInstanceId', 'MappingBasis', 'EvidenceFile', 'EvidenceSha256',
                        'MetadataSha256', 'MigrationRunId', 'IdentityRunId', 'ReportSha256',
                        'LegacyProgramBindingsSha256', 'LegacyCount', 'CurrentCount', 'BindingStatus',
                        'metadata_row', 'evidence', 'method'])
            provenance_index = publish_migration_provenance(stage, model)
            write_json(stage / 'validation/COVERAGE.json', model.coverage)
            write_json(stage / 'validation/INDEX_COUNTS.json', counts)
            write_json(stage / 'validation/DRY_RUN.json', {'machine': asset_id, 'revision_id': model.revision, **model.coverage})
            write_json(stage / 'validation/EVIDENCE_INDEX.json', {'builder_version': VERSION, 'sqlite_integrity': 'ok',
                       'foreign_keys': 'ok', 'counts': counts, 'migration_provenance': provenance_index})
            template_root = Path(__file__).resolve().parents[2] / 'machine_pack_templates/schemas'
            for layer in ('hmi', 'electrical', 'drive', 'runtime', 'service_graph'):
                folder = stage / ('drives' if layer == 'drive' else layer)
                folder.mkdir()
                subset = [r for r in derived['engineering_entities'] if r['layer'] == layer]
                output_csv(folder / 'ENTITIES.csv', subset, TABLES['engineering_entities'][1].split())
                output_csv(folder / 'LINKS.csv', [r for r in derived['engineering_links'] if r['layer'] == layer], TABLES['engineering_links'][1].split())
                write_json(folder / 'INVENTORY.json', model.layer_inventories.get(layer, {'complete': False, 'reason': 'NOT_SUPPLIED'}))
                write_json(folder / 'REJECTED.json', [r for r in derived['engineering_rejected'] if r['layer'] == layer])
                for table in sorted({r['table_name'] for r in subset}):
                    schema = template_root / (table + '.csv')
                    import csv as _csv
                    header = next(_csv.reader(schema.read_text(encoding='utf-8-sig').splitlines()))
                    rows = [dict(r['payload'], entity_id=r['entity_id'], component_id=r['component_id'],
                                 evidence_id=r['evidence_id'], revision_id=model.revision,
                                 program_instance_id=r['program_instance_id'], binding_status=r['binding_status'])
                            for r in subset if r['table_name'] == table]
                    output_csv(folder / (table + '.csv'), rows, header)
                (folder / 'README.md').write_text('# ' + layer + '\n\nOffline normalized export imports with hashed source evidence. See INVENTORY.json and REJECTED.json.\nRuntime observations are saved snapshots, never live state.\n', encoding='utf-8')
            artifact_hashes = {p.relative_to(stage).as_posix(): file_hash(p) for p in stage.rglob('*') if p.is_file()}
            manifest = dict(schema_version=SCHEMA_VERSION, builder_version=VERSION, asset_id=asset_id, revision_id=model.revision,
                            input_digest=model.input_digest, retention_mode='CONTENT_ADDRESSED_RAW', runtime_mode='OFFLINE',
                            projects=model.projects, components=[public(c) for c in model.components.values()],
                            sources=[public(v) for v in model.files.values()], artifact_hashes=artifact_hashes,
                            coverage=model.coverage, index_counts=counts,
                            migration_provenance=provenance_index,
                            physical_identity=identity_ctx or {},
                            identity_rule='asset_uuid/revision/project/station/cpu/component/program/block/network',
                            index='index.sqlite', imported_layers=sorted(model.layer_inventories),
                            limitations=['Syntactic PLC graph; no arbitrary STL decompilation or simulation.',
                                         'Cross-CPU mapping requires explicit, provenance-backed input.',
                                         'Source-object retention covers PLC and supplied normalized engineering-layer evidence; proprietary native extraction is not implemented.'])
            write_json(stage / 'manifest.json', manifest)
            if target.exists():
                # Existing corrupt derived files are preserved for review; valid source objects are never overwritten.
                old = revisions / ('.invalid_' + model.revision + '_' + uuid.uuid4().hex)
                target.rename(old)
                try:
                    stage.rename(target)
                except Exception:
                    old.rename(target)
                    raise
            else:
                stage.rename(target)
        finally:
            if stage.exists():
                shutil.rmtree(stage)
    manifest = load_json(target / 'manifest.json')
    asset_meta = dict(asset_meta or {})
    canonical_name = (asset_meta.get('CanonicalDisplayName') or asset_meta.get('DisplayName') or
                      model.info.get('DisplayName') or model.info.get('AssetDisplay') or asset_id)
    meta_aliases = asset_meta.get('ResolvedAliases', [])
    if isinstance(meta_aliases, str):
        meta_aliases = [x.strip() for x in re.split('[;|]', meta_aliases) if x.strip()]
    asset_obj = dict(schema_version=SCHEMA_VERSION, asset_id=asset_id, physical_asset_uuid=asset_id,
                     canonical_name=canonical_name,
                     aliases=sorted(set([asset_id, *model.aliases, *meta_aliases, canonical_name])),
                     active_revision=model.revision, component_count=len(model.components),
                     known_gaps=sorted(set(g['code'] for g in read_csv(target / 'validation/GAPS.csv'))))
    # Active pointer moves only after complete index/evidence validation and directory publication.
    write_json(asset_dir / 'IDENTITY_REGISTRY.json', registry)
    write_json(asset_dir / 'asset.json', asset_obj)
    return dict(asset_id=asset_id, canonical_name=asset_obj['canonical_name'], active_revision=model.revision,
                coverage=manifest['coverage'], index_counts=manifest['index_counts'], reused=reused)


def build_catalog(packs_root, summaries=None):
    # Read existing asset manifests: an --asset build must not drop other machines.
    assets = []
    for p in sorted(packs_root.glob('*/asset.json')):
        a = load_json(p)
        assets.append(a)
    tmp = packs_root / ('catalog.' + uuid.uuid4().hex + '.sqlite')
    c = sqlite3.connect(tmp)
    try:
        c.executescript('CREATE TABLE assets(asset_id TEXT PRIMARY KEY,canonical_name TEXT,active_revision TEXT); CREATE TABLE aliases(asset_id TEXT,alias TEXT);')
        for a in assets:
            c.execute('INSERT INTO assets VALUES(?,?,?)', (a['asset_id'], a['canonical_name'], a['active_revision']))
            c.executemany('INSERT INTO aliases VALUES(?,?)', [(a['asset_id'], x) for x in a['aliases']])
        c.commit()
    finally:
        c.close()
    tmp.replace(packs_root / 'catalog.sqlite')
    write_json(packs_root / 'catalog.json', {'schema_version': SCHEMA_VERSION, 'assets': assets})
    # Global map explicitly reports coverage only for available checkpoint inventories.
    cov = []
    for a in assets:
        manifest = load_json(packs_root / a['asset_id'] / 'revisions' / a['active_revision'] / 'manifest.json')
        cov.append({'asset_id': a['asset_id'], **manifest.get('coverage', {})})
    write_json(packs_root / 'GLOBAL_COVERAGE.json', {'scope': 'AVAILABLE_MACHINE_PACKS_ONLY', 'assets': cov,
                  'all_inventories_complete': all(x.get('machine_pack_complete', False) for x in cov),
                  'all_plc_inventories_complete': all(x.get('plc_inventory_complete', False) for x in cov),
                  'full_step7_exports': 0,
                  'totals': {key: sum(x.get(key, 0) for x in cov) for key in ('expected_block_instances', 'source_reliable', 'protected', 'manual_required', 'technical_unresolved', 'identity_ambiguous')}})


def load_aliases(path):
    out = defaultdict(list)
    for row in read_csv(path) if path else []:
        for key in ('DisplayName', 'Alias', 'Aliases'):
            out[row.get('AssetId', '')].extend(x.strip() for x in re.split('[;|]', row.get(key, '')) if x.strip())
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--factory-export', required=True)
    ap.add_argument('--state')
    ap.add_argument('--assets-root')
    ap.add_argument('--out-root')
    ap.add_argument('--asset', action='append', dest='assets')
    ap.add_argument('--aliases')
    ap.add_argument('--physical-registry', required=True, help='Authoritative ACTIVE physical asset registry CSV.')
    ap.add_argument('--physical-bindings', required=True, help='Authoritative REVIEWED/PROVEN project->asset_uuid bindings CSV.')
    ap.add_argument('--canonical-metadata', help='Optional reviewed canonical names/aliases CSV.')
    ap.add_argument('--boundary-report', help='Optional JSON report for the physical-asset hard boundary.')
    ap.add_argument('--require-all-bound', action='store_true', help='Fail if any state.csv row lacks an authoritative binding.')
    ap.add_argument('--dry-run', action='store_true', help='Read-only coverage/identity plan; no output tree is changed.')
    ap.add_argument('--report', help='Optional explicitly selected JSON dry-run report.')
    args = ap.parse_args(argv)
    factory = Path(args.factory_export).resolve()
    assets = Path(args.assets_root).resolve() if args.assets_root else factory / 'assets'
    packs = Path(args.out_root).resolve() if args.out_root else factory / 'machine_packs'
    state_path = Path(args.state) if args.state else factory / 'state.csv'
    registry_path = Path(args.physical_registry).resolve()
    bindings_path = Path(args.physical_bindings).resolve()
    canonical_path = Path(args.canonical_metadata).resolve() if args.canonical_metadata else None
    if not state_path.is_file():
        raise ValueError('STATE_NOT_FOUND: ' + str(state_path))
    if not registry_path.is_file():
        raise ValueError('PHYSICAL_REGISTRY_NOT_FOUND: ' + str(registry_path))
    if not bindings_path.is_file():
        raise ValueError('PHYSICAL_BINDINGS_NOT_FOUND: ' + str(bindings_path))
    rows = read_csv(state_path)
    grouped, boundary_report, identity = plan_machine_pack_boundary(
        rows, read_csv(registry_path), read_csv(bindings_path),
        read_csv(canonical_path) if canonical_path and canonical_path.is_file() else [],
        args.assets, args.require_all_bound)
    boundary_report['InputHashes'] = {
        'state': file_hash(state_path), 'registry': file_hash(registry_path),
        'bindings': file_hash(bindings_path),
        'canonical_metadata': file_hash(canonical_path) if canonical_path and canonical_path.is_file() else ''}
    if args.boundary_report:
        write_json(Path(args.boundary_report), boundary_report)
    if not boundary_report.get('Completed'):
        raise ValueError('PHYSICAL_ASSET_BOUNDARY_FAILED: ' + ';'.join(boundary_report.get('Errors', [])))
    if not grouped:
        raise ValueError('No authoritative physical assets with matching state rows')
    aliases = load_aliases(Path(args.aliases) if args.aliases else None)
    legacy_aliases = dict(aliases)
    for aid, meta in identity['Registry'].items():
        aliases[aid].extend(meta.get('ResolvedAliases', []))
        legacy = (meta.get('LegacyAssetId') or '').strip()
        if legacy:
            aliases[aid].extend(legacy_aliases.get(legacy, []))
            aliases[aid].extend(legacy_aliases.get(legacy.casefold(), []))
    registry_sha = file_hash(registry_path)
    bindings_sha = file_hash(bindings_path)
    summaries = []
    if args.dry_run:
        for aid, subset in sorted(grouped.items()):
            ctx = identity_context(aid, subset, identity['Bindings'], identity['Registry'][aid], registry_sha, bindings_sha)
            model = MachineModel(aid, subset, factory, assets, aliases.get(aid), packs, identity_context=ctx)
            summaries.append({'machine': aid, 'canonical_name': identity['Registry'][aid].get('CanonicalDisplayName') or identity['Registry'][aid].get('DisplayName') or aid,
                              'revision_id': model.revision, **model.coverage, 'gaps': model.gaps})
        report = {'mode': 'OFFLINE_DRY_RUN', 'full_step7_exports': 0, 'physical_asset_boundary': boundary_report, 'machines': summaries}
        if args.report:
            report_path = Path(args.report).resolve()
            if under(report_path, assets) or report_path == factory / 'state.csv':
                raise ValueError('Report cannot overwrite canonical inputs')
            write_json(report_path, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if under(packs, assets) or under(assets, packs):
        raise ValueError('Output pack tree must be separate from canonical assets')
    packs.mkdir(parents=True, exist_ok=True)
    lock = packs / '.build.lock'
    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(str(os.getpid()))
        for aid, subset in sorted(grouped.items()):
            ctx = identity_context(aid, subset, identity['Bindings'], identity['Registry'][aid], registry_sha, bindings_sha)
            result = build_asset(aid, subset, factory, assets, packs, aliases,
                                 ownership_bindings=identity['Bindings'], asset_meta=identity['Registry'][aid], identity_ctx=ctx)
            summaries.append(result)
            print('[MachinePack] ' + aid + ': ' + ('REUSED' if result['reused'] else 'BUILT') + ' ' + result['active_revision'])
        build_catalog(packs)
        write_json(packs / 'PHYSICAL_ASSET_BOUNDARY.json', boundary_report)
        write_json(packs / 'BUILD_SUMMARY.json', {'builder_version': VERSION, 'full_step7_exports': 0,
                   'physical_asset_boundary': boundary_report, 'assets': summaries})
    finally:
        lock.unlink(missing_ok=True)
    return 0


# Public compatibility names used by existing offline tooling.
read_csv_auto = read_csv
write_csv_compat = write_csv
sha256_file = file_hash

if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (ValueError, OSError, sqlite3.Error) as exc:
        print('FATAL: ' + str(exc), file=sys.stderr)
        raise SystemExit(2)
