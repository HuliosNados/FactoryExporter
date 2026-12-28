"""CLI for experimental Subsystem 09 MC7 / STL bytecode reader.

Emits strictly valid JSON lines (`allow_nan=False`) per executable block, or
rendered STL text when `--stl` is passed. A nonzero exit code invalidates any
partial stdout output.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys

from coordinator.native_reader.impl.sub06_ssb import Invalid

from . import MC7Error, read_folder


def _parse_block_filter(spec: str) -> tuple[str, int]:
    m = re.fullmatch(r"(OB|FC|SFC|FB|SFB)(\d+)", spec.strip().upper())
    if not m:
        raise MC7Error("INVALID_BLOCK_FILTER", spec)
    return m.group(1), int(m.group(2))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="ombstx/offline/<FolderID>")
    parser.add_argument("--block", help="Filter to one block, e.g. FC19, FC521, OB100")
    parser.add_argument("--lang", choices=("EN", "DE"), default="EN", help="STL mnemonic language")
    parser.add_argument("--fold-opn", action="store_true", help="Fold OPN DB n + DB* into DBn.DB*")
    parser.add_argument("--stl", action="store_true", help="Include rendered STL networks in JSON")
    parser.add_argument("--summary", action="store_true", help="Omit raw Machine IR instruction arrays")
    parser.add_argument(
        "--diagnostic",
        action="store_true",
        help="Non-strict mode: preserve raw MC5CODE/ADDINFO hex and diagnostics on MC7Error",
    )
    args = parser.parse_args()

    try:
        bf = _parse_block_filter(args.block) if args.block else None
        report = read_folder(
            args.folder,
            strict=not args.diagnostic,
            include_instructions=not args.summary,
            include_stl=args.stl,
            lang=args.lang,
            fold_opn=args.fold_opn,
            block_filter=bf,
        )
    except (Invalid, MC7Error) as exc:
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
