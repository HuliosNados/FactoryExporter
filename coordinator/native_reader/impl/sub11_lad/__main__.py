"""CLI for experimental Subsystem 11 LAD / FBD canonical tree reader.

Emits strictly valid JSON lines (`allow_nan=False`). Pass an offline block folder
(`ombstx/offline/<FID>`) with optional `--project`/`--meta-root`/`--ser-file` for
symbolic resolution. A nonzero exit code invalidates any partial output.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys

from coordinator.native_reader.impl.sub06_ssb import Invalid
from coordinator.native_reader.impl.sub09_mc7 import MC7Error
from coordinator.native_reader.impl.sub10_call import CallError, load_symbols_for_folder
from coordinator.native_reader.impl.sub12_sources import SrcError

from . import EXECUTABLE_KINDS, LADError, read_folder


def _parse_block_filter(spec: str) -> tuple[str, int]:
    m = re.fullmatch(r"(OB|FB|FC)(\d+)", spec.strip().upper())
    if not m or m.group(1) not in EXECUTABLE_KINDS:
        raise LADError("INVALID_BLOCK_FILTER", spec)
    return m.group(1), int(m.group(2))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="ombstx/offline/<FolderID>")
    parser.add_argument("--project", type=Path, help="Optional .s7p project path for symbol resolution")
    parser.add_argument("--meta-root", type=Path, help="Metadata catalog root (required with --project)")
    parser.add_argument("--ser-file", type=Path, help="366_S7ser.dat path (required with --project)")
    parser.add_argument("--block", help="Filter to one block, e.g. FC504, FB32, OB1")
    parser.add_argument("--trees", action="store_true", help="Include full per-network canonical TreeNode JSON")
    parser.add_argument("--roundtrip", action="store_true", help="Verify canonical emit_alist round-trip and idempotence")
    parser.add_argument("--summary", action="store_true", help="Omit per-network tree arrays (default unless --trees)")
    parser.add_argument("--lang", choices=("EN", "DE"), default="EN", help="STL mnemonic language")
    parser.add_argument(
        "--diagnostic",
        action="store_true",
        help="Non-strict mode: preserve raw hex and diagnostics on structural errors",
    )
    args = parser.parse_args()

    sym_args = (args.project, args.meta_root, args.ser_file)
    if any(x is not None for x in sym_args) and not all(x is not None for x in sym_args):
        parser.error("--project, --meta-root, and --ser-file must be provided together")

    try:
        smap = None
        sym_by_name = None
        if args.project is not None:
            smap, sym_by_name = load_symbols_for_folder(
                args.project,
                args.folder.name,
                args.meta_root,
                args.ser_file,
            )
        bf = _parse_block_filter(args.block) if args.block else None
        report = read_folder(
            args.folder,
            smap=smap,
            sym_by_name=sym_by_name,
            lang=args.lang,
            strict=not args.diagnostic,
            include_trees=bool(args.trees and not args.summary),
            verify_roundtrip=args.roundtrip,
            block_filter=bf,
        )
    except (LADError, CallError, MC7Error, SrcError, Invalid) as exc:
        print(exc, file=sys.stderr)
        return 1

    blocks = report["blocks"]
    if args.block and len(blocks) != 1:
        print(f"{len(blocks)} matches for {args.block}", file=sys.stderr)
        return 1

    for blk in blocks:
        print(json.dumps(blk, separators=(",", ":"), allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
