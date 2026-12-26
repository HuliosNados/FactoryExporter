#!/usr/bin/env python3
"""Compatibility entry point. v3 builds all evidence atomically in BuildMachinePacks."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
from pack_core import VERSION, load_json


def enrich_revision(factory, rev):
    manifest = load_json(rev / 'manifest.json', {})
    if manifest.get('builder_version') != VERSION:
        return {'reused': False, 'status': 'LEGACY_REBUILD_REQUIRED', 'counts': {}}
    return {'reused': True, 'status': 'INTEGRATED_EVIDENCE', 'validation': 'NOT_RECHECKED_USE_BUILDER',
            'counts': manifest['index_counts']}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--factory-export', required=True)
    ap.add_argument('--packs-root')
    args = ap.parse_args()
    factory = Path(args.factory_export).resolve()
    packs = Path(args.packs_root).resolve() if args.packs_root else factory / 'machine_packs'
    for p in sorted(packs.glob('*/asset.json')):
        a = load_json(p)
        result = enrich_revision(factory, p.parent / 'revisions' / a['active_revision'])
        print(json.dumps({'asset_id': a['asset_id'], **result}, ensure_ascii=False))
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
