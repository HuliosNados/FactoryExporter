#!/usr/bin/env python3
"""Read-only machine/revision/component-scoped query and exact source hydration."""
from __future__ import annotations
import argparse
import json
import re
import sqlite3
from collections import deque
from pathlib import Path
from pack_core import load_json, safe_child, file_hash, text_auto, norm_address, stable

QUERY_SCOPE_VERSION = "physical-asset-query-scope-v1"


def dbro(path):
    c = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA query_only=ON')
    return c


def record(row):
    if row is None:
        return None
    value = dict(row)
    raw = value.pop('row_json', None)
    return {**(json.loads(raw) if raw else {}), **value}


def resolve_asset(root, query):
    q = query.casefold().replace('ё', 'е')
    hits = set()
    for a in load_json(root / 'catalog.json', {}).get('assets', []):
        for alias in a.get('aliases', [a['asset_id'], a.get('canonical_name', '')]):
            text = alias.casefold().replace('ё', 'е').strip()
            if text and re.search(r'(?<!\w)' + re.escape(text) + r'(?!\w)', q):
                hits.add(a['asset_id'])
    if len(hits) == 1:
        return {'status': 'resolved', 'asset_id': next(iter(hits))}
    return {'status': 'ambiguous' if hits else 'unresolved', 'candidates': sorted(hits)}


def _project_keys(items):
    return {str(x.get('project_key', '')).strip() for x in (items or []) if str(x.get('project_key', '')).strip()}


def _index_metadata(c):
    try:
        return {str(row['key']): str(row['value']) for row in c.execute('SELECT key,value FROM metadata')}
    except sqlite3.Error as exc:
        raise ValueError('QUERY_SCOPE_METADATA_MISSING') from exc


def active_scope(root, asset, revision=None):
    # The query boundary is exact physical asset_uuid, never a display name/folder/legacy AssetId.
    asset_dir = safe_child(root, asset)
    a = load_json(asset_dir / 'asset.json')
    if not a or a.get('asset_id') != asset:
        raise ValueError('UNKNOWN_ASSET: ' + asset)
    if a.get('physical_asset_uuid') != asset:
        raise ValueError('QUERY_SCOPE_ASSET_JSON_UUID_MISMATCH: ' + asset)
    rid = revision or a.get('active_revision')
    if not rid:
        raise ValueError('UNKNOWN_REVISION: ' + str(rid))
    rev = safe_child(asset_dir / 'revisions', rid)
    manifest_path = rev / 'manifest.json'
    if not manifest_path.exists():
        raise ValueError('UNKNOWN_REVISION: ' + rid)
    manifest = load_json(manifest_path, {})
    if manifest.get('asset_id') != asset:
        raise ValueError('QUERY_SCOPE_MANIFEST_ASSET_MISMATCH: ' + asset)
    if manifest.get('revision_id') != rid:
        raise ValueError('QUERY_SCOPE_MANIFEST_REVISION_MISMATCH: ' + rid)
    physical = manifest.get('physical_identity') or {}
    if physical.get('asset_uuid') != asset:
        raise ValueError('QUERY_SCOPE_PHYSICAL_IDENTITY_MISMATCH: ' + asset)
    index_path = rev / 'index.sqlite'
    expected_index_sha = (manifest.get('artifact_hashes') or {}).get('index.sqlite')
    if not expected_index_sha or not index_path.is_file() or file_hash(index_path) != expected_index_sha:
        raise ValueError('QUERY_SCOPE_INDEX_HASH_MISMATCH: ' + asset + ':' + rid)
    c = dbro(index_path)
    try:
        meta = _index_metadata(c)
        if meta.get('asset_id') != asset:
            raise ValueError('QUERY_SCOPE_INDEX_ASSET_MISMATCH: ' + asset)
        if meta.get('revision_id') != rid:
            raise ValueError('QUERY_SCOPE_INDEX_REVISION_MISMATCH: ' + rid)
        db_projects = {str(row[0]).strip() for row in c.execute('SELECT project_key FROM projects') if str(row[0]).strip()}
        source_projects = {str(row[0]).strip() for row in c.execute('SELECT DISTINCT project_key FROM sources') if str(row[0]).strip()}
    finally:
        c.close()
    manifest_projects = _project_keys(manifest.get('projects'))
    identity_projects = _project_keys(physical.get('projects'))
    if db_projects != manifest_projects or not identity_projects or not identity_projects.issubset(db_projects):
        raise ValueError('QUERY_SCOPE_PROJECT_SET_MISMATCH: ' + asset)
    if not source_projects.issubset(db_projects):
        raise ValueError('QUERY_SCOPE_SOURCE_PROJECT_OUTSIDE_ASSET: ' + asset)
    scope = {
        'scope_version': QUERY_SCOPE_VERSION,
        'asset_uuid': asset,
        'revision_id': rid,
        'project_keys': sorted(db_projects),
        'index_sha256': expected_index_sha,
        'verified': True,
    }
    return a, rid, rev, scope


def active(root, asset, revision=None):
    a, rid, rev, _ = active_scope(root, asset, revision)
    return a, rid, rev


def component(c, value):
    if value is None:
        return None
    rows = c.execute('SELECT component_id FROM components WHERE component_id=? OR label=?', (value, value)).fetchall()
    if not rows:
        wanted = value.casefold()
        rows = [r for r in (record(row) for row in c.execute('SELECT * FROM components'))
                if wanted in {str(alias).casefold() for alias in
                              [r.get('display_name', ''), r.get('role', ''), *r.get('role_aliases', [])] if alias}]
    if len(rows) != 1:
        raise ValueError('UNKNOWN_OR_AMBIGUOUS_COMPONENT: ' + value)
    return rows[0]['component_id']


def filters(cid=None, pid=None, prefix=''):
    parts, params = [], []
    if cid:
        parts.append(prefix + 'component_id=?')
        params.append(cid)
    if pid:
        parts.append(prefix + 'program_instance_id=?')
        params.append(pid)
    return ''.join(' AND ' + p for p in parts), params


def search(c, query, cid=None, pid=None, limit=20):
    scope, params = filters(cid, pid)
    terms = re.findall(r'[\w+.-]{1,}', query, re.U)[:12]
    results = {}
    channels = []
    exact = norm_address(query)
    # Exact technical addresses have their own channel inside the same hard scope.
    rows = c.execute('SELECT evidence_id,reference AS title,block AS text FROM plc_xrefs WHERE reference=?' + scope + ' ORDER BY line LIMIT ?', [exact, *params, limit]).fetchall()
    channels.append((2.0, rows))
    if terms:
        quoted = ['"' + t.replace('"', '""') + '"' for t in terms]
        for expression, weight in [(' AND '.join(quoted), 1.0), (' OR '.join(quoted), 0.4)]:
            rows = c.execute('SELECT component_id,program_instance_id,entity_id,evidence_id,title,snippet(search_fts,5,\'[\',\']\',\'…\',32) AS text FROM search_fts WHERE search_fts MATCH ?' + scope + ' ORDER BY rank LIMIT ?', [expression, *params, limit]).fetchall()
            channels.append((weight, rows))
    for weight, rows in channels:
        for rank, row in enumerate(rows, 1):
            obj = dict(row)
            eid = obj['evidence_id']
            if eid not in results:
                ev = record(c.execute('SELECT * FROM evidence WHERE evidence_id=?', (eid,)).fetchone())
                results[eid] = {**obj, 'evidence': ev, 'score': 0.0}
            results[eid]['score'] += weight / (60 + rank)
    return sorted(results.values(), key=lambda x: (-x['score'], x['evidence_id']))[:limit]


def read_source(c, packs, evidence_id, scope=None):
    e = record(c.execute('SELECT * FROM evidence WHERE evidence_id=?', (evidence_id,)).fetchone())
    if e is None:
        raise ValueError('EVIDENCE_NOT_FOUND')
    source = record(c.execute('SELECT * FROM sources WHERE source_key=?', (e['source_key'],)).fetchone())
    if source is None:
        raise ValueError('SOURCE_NOT_FOUND_FOR_EVIDENCE')
    if scope is not None and source.get('project_key') not in set(scope.get('project_keys', [])):
        raise ValueError('QUERY_SCOPE_SOURCE_OUTSIDE_ASSET: ' + str(source.get('project_key', '')))
    path = safe_child(packs, source['object_locator'])
    if not path.is_file() or file_hash(path) != e['source_sha256']:
        raise ValueError('SOURCE_HASH_MISMATCH_OR_MISSING: ' + e['source_key'])
    text, encoding = text_auto(path)
    lines = text.splitlines(keepends=True)
    if not 1 <= e['line_start'] <= e['line_end'] <= len(lines):
        raise ValueError('SOURCE_FRAGMENT_OUT_OF_RANGE')
    return {**e, 'original_locator': source['original_locator'], 'object_locator': source['object_locator'],
            'encoding': encoding, 'text': ''.join(lines[e['line_start'] - 1:e['line_end']])}


def trace(c, reference, cid=None, pid=None, depth=2, cross_cpu=False, limit=200):
    scope, args = filters(cid, pid)
    starts = c.execute("SELECT * FROM graph_nodes WHERE kind='REFERENCE' AND label=?" + scope, [norm_address(reference), *args]).fetchall()
    if len(starts) != 1:
        return {'status': 'ambiguous' if starts else 'not_found', 'candidates': [record(x) for x in starts]}
    queue = deque([(starts[0]['id'], 0)])
    seen, edges = {starts[0]['id']}, {}
    while queue and len(edges) < limit:
        entity, level = queue.popleft()
        if level >= depth:
            continue
        for row in c.execute("SELECT * FROM graph_edges WHERE (src=? OR dst=?) AND confidence='VERIFIED' AND rel<>'CONTAINS'", (entity, entity)):
            if row['rel'] == 'CPU_TRANSFER' and not cross_cpu:
                continue
            other = row['dst'] if row['src'] == entity else row['src']
            endpoint = c.execute('SELECT program_instance_id FROM graph_nodes WHERE id=?',(other,)).fetchone()
            if not cross_cpu and endpoint and endpoint['program_instance_id'] and endpoint['program_instance_id'] != starts[0]['program_instance_id']:
                continue
            edges[row['id']] = record(row)
            if other not in seen:
                seen.add(other)
                queue.append((other, level + 1))
            if len(edges) >= limit:
                break
    return {'status': 'ok', 'mode': 'OFFLINE', 'edges': list(edges.values()), 'bounded': bool(queue) or len(edges) >= limit}


def engineering(c, layer=None, cid=None, pid=None, limit=100):
    clauses=[];params=[]
    if layer:clauses.append('layer=?');params.append(layer)
    if cid:clauses.append('(component_id=? OR plc_component_id=?)');params.extend([cid,cid])
    if pid:clauses.append('program_instance_id=?');params.append(pid)
    sql='SELECT * FROM engineering_entities'+(' WHERE '+' AND '.join(clauses) if clauses else '')+' ORDER BY entity_id LIMIT ?'
    return [record(row) for row in c.execute(sql,[*params,max(1,min(limit,1000))])]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--packs-root', required=True)
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('resolve'); p.add_argument('query')
    actions = {}
    for name in ('asset', 'components', 'programs', 'conflicts', 'saved', 'search', 'block', 'network', 'xref', 'read', 'trace', 'engineering'):
        p = sub.add_parser(name); p.add_argument('asset_id'); p.add_argument('--revision')
        actions[name] = p
    for name in ('search', 'block', 'network', 'xref', 'trace', 'engineering', 'saved'):
        actions[name].add_argument('--component'); actions[name].add_argument('--program')
    actions['engineering'].add_argument('--layer', choices=['hmi','electrical','drive','runtime','service_graph']); actions['engineering'].add_argument('--limit',type=int,default=100)
    actions['search'].add_argument('query'); actions['search'].add_argument('--limit', type=int, default=20)
    actions['block'].add_argument('block')
    actions['network'].add_argument('block'); actions['network'].add_argument('number', type=int)
    actions['xref'].add_argument('reference'); actions['xref'].add_argument('--access', choices=['READ', 'WRITE', 'READ_WRITE', 'UNKNOWN'])
    actions['read'].add_argument('evidence_id')
    actions['trace'].add_argument('reference'); actions['trace'].add_argument('--depth', type=int, default=2); actions['trace'].add_argument('--cross-cpu', action='store_true')
    args = ap.parse_args(argv); root = Path(args.packs_root).resolve()
    if args.cmd == 'resolve':
        print(json.dumps(resolve_asset(root, args.query), ensure_ascii=False, indent=2)); return 0
    a, rid, rev, query_scope = active_scope(root, args.asset_id, args.revision)
    if args.cmd == 'asset':
        result = {'asset': a, 'manifest': load_json(rev / 'manifest.json')}
    else:
        c = dbro(rev / 'index.sqlite')
        try:
            cid = component(c, getattr(args, 'component', None)); pid = getattr(args, 'program', None)
            if pid and not c.execute('SELECT 1 FROM plc_programs WHERE program_instance_id=?' + (' AND component_id=?' if cid else ''), [pid] + ([cid] if cid else [])).fetchone():
                raise ValueError('PROGRAM_NOT_IN_SELECTED_SCOPE')
            scope, params = filters(cid, pid)
            if args.cmd in ('components', 'programs', 'conflicts'):
                table = {'components': 'components', 'programs': 'plc_programs', 'conflicts': 'gaps'}[args.cmd]
                result = [record(x) for x in c.execute('SELECT * FROM ' + table)]
            elif args.cmd == 'saved':
                result = {'mode':'SAVED', 'live':False, 'snapshots':engineering(c,'runtime',cid,pid)}
            elif args.cmd == 'engineering':
                result = engineering(c,args.layer,cid,pid,args.limit)
            elif args.cmd == 'search':
                result = search(c, args.query, cid, pid, max(1, min(args.limit, 100)))
            elif args.cmd == 'block':
                result = [record(x) for x in c.execute('SELECT * FROM plc_blocks WHERE block=?' + scope, [norm_address(args.block), *params])]
            elif args.cmd == 'xref':
                sql = 'SELECT * FROM plc_xrefs WHERE reference=?' + scope
                if args.access:
                    sql += ' AND access=?'; params.append(args.access)
                result = [record(x) for x in c.execute(sql, [norm_address(args.reference), *params])]
            elif args.cmd == 'network':
                rows = c.execute('SELECT * FROM source_networks WHERE block=? AND network=?' + scope, [norm_address(args.block), args.number, *params]).fetchall()
                result = read_source(c, root, rows[0]['evidence_id'], query_scope) if len(rows) == 1 else {'status': 'ambiguous' if rows else 'not_found', 'candidates': [record(x) for x in rows]}
            elif args.cmd == 'read':
                result = read_source(c, root, args.evidence_id, query_scope)
            elif args.cmd == 'trace':
                result = trace(c, args.reference, cid, pid, max(0, min(args.depth, 8)), args.cross_cpu)
        finally:
            c.close()
    print(json.dumps({'asset_id': args.asset_id, 'asset_uuid': args.asset_id, 'revision_id': rid, 'query_scope': query_scope, 'result': result}, ensure_ascii=False, indent=2))
    return 0

if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError, sqlite3.Error) as exc:
        print('ERROR: ' + str(exc))
        raise SystemExit(2)
