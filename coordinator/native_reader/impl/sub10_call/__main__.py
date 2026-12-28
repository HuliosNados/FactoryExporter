"""CLI for experimental Subsystem 10 CALL, macro, and symbolic operand reader.

Emits strictly valid JSON lines (`allow_nan=False`) per executable block.
Optionally loads the folder's STEP 7 symbol table when `--project`, `--meta-root`,
and `--ser-file` are provided. A nonzero exit code invalidates any partial output.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys

from coordinator.native_reader.impl.sub06_ssb import Invalid
from coordinator.native_reader.impl.sub09_mc7 import MC7Error

from . import CallError, load_symbols_for_folder, read_folder


def _parse_block_filter(spec: str) -> tuple[str, int]:
    m = re.fullmatch(r"(OB|FC|SFC|FB|SFB)(\d+)", spec.strip().upper())
    if not m:
        raise CallError("INVALID_BLOCK_FILTER", spec)
    return m.group(1), int(m.group(2))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="ombstx/offline/<FolderID>")
    parser.add_argument("--block", help="Filter to one block, e.g. FC1309, FB1509, OB1")
    parser.add_argument("--project", type=Path, help="Optional .s7p project for global symbol table binding")
    parser.add_argument("--meta-root", type=Path, help="Metadata catalog root (required with --project)")
    parser.add_argument("--ser-file", type=Path, help="366_S7ser.dat path (required with --project)")
    parser.add_argument("--lang", choices=("EN", "DE"), default="EN", help="STL mnemonic/address language")
    parser.add_argument("--stl", action="store_true", help="Include rendered reduced STL statements in JSON")
    parser.add_argument("--summary", action="store_true", help="Omit per-network detailed IR arrays")
    parser.add_argument("--no-resolve", action="store_true", help="Skip Sub06/07/08 symbolic operand index")
    parser.add_argument(
        "--diagnostic",
        action="store_true",
        help="Non-strict mode: preserve raw hex and diagnostics on CallError/MC7Error",
    )
    args = parser.parse_args()

    if args.project and not (args.meta_root and args.ser_file):
        parser.error("--project requires both --meta-root and --ser-file")

    try:
        bf = _parse_block_filter(args.block) if args.block else None
        smap = None
        sym_by_name = None
        if args.project:
            smap, sym_by_name = load_symbols_for_folder(
                args.project,
                args.folder.name,
                args.meta_root,
                args.ser_file,
            )
        report = read_folder(
            args.folder,
            smap=smap,
            sym_by_name=sym_by_name,
            strict=not args.diagnostic,
            include_details=not args.summary,
            include_stl=args.stl,
            resolve_operands=not args.no_resolve,
            lang=args.lang,
            block_filter=bf,
        )
    except (Invalid, MC7Error, CallError) as exc:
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
