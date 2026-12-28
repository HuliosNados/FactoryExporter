"""CLI for experimental Subsystem 12 sources, comments, labels, and block metadata reader.

Emits strictly valid JSON lines (`allow_nan=False`). Pass an offline block folder
(`ombstx/offline/<FID>`) for block headers/`group2`/`UDA`/comments/labels, or
pass `--sources` with a `.s7p` project path (or project directory) to read
`s7asrcom/` stored sources. A nonzero exit code invalidates any partial output.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys

from coordinator.native_reader.impl.sub06_ssb import Invalid
from coordinator.native_reader.impl.sub09_mc7 import MC7Error

from . import SrcError, read_folder, read_project_sources


def _parse_block_filter(spec: str) -> tuple[str, int]:
    m = re.fullmatch(r"(OB|FC|SFC|FB|SFB|DB|UDT|VAT)(\d+)", spec.strip().upper())
    if not m:
        raise SrcError("INVALID_BLOCK_FILTER", spec)
    return m.group(1), int(m.group(2))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path, help="ombstx/offline/<FolderID> or .s7p project (with --sources)")
    parser.add_argument("--sources", action="store_true", help="Read s7asrcom/ stored sources for a project")
    parser.add_argument("--meta-root", type=Path, help="Metadata catalog root (optional with --sources for RES check)")
    parser.add_argument("--ser-file", type=Path, help="366_S7ser.dat path (optional with --sources for RES check)")
    parser.add_argument("--content", action="store_true", help="Include decoded CP1252 source text (with --sources)")
    parser.add_argument("--block", help="Filter to one block, e.g. FB10, FC6, DB71, VAT3")
    parser.add_argument("--decl-comments", action="store_true", help="Include Sub08-gated group1 declaration comments")
    parser.add_argument("--labels", action="store_true", help="Resolve jump labels using group0 + group2 T1 gate")
    parser.add_argument("--summary", action="store_true", help="Omit per-network comment detail arrays")
    parser.add_argument(
        "--diagnostic",
        action="store_true",
        help="Non-strict mode: preserve raw hex and diagnostics on SrcError/MC7Error",
    )
    args = parser.parse_args()

    if (args.meta_root is None) != (args.ser_file is None):
        parser.error("--meta-root and --ser-file must be provided together")

    try:
        if args.sources:
            res = read_project_sources(
                args.target,
                meta_root=args.meta_root,
                ser_file=args.ser_file,
                include_content=args.content,
                strict=not args.diagnostic,
            )
            print(json.dumps(res, separators=(",", ":"), allow_nan=False))
            return 0

        bf = _parse_block_filter(args.block) if args.block else None
        report = read_folder(
            args.target,
            strict=not args.diagnostic,
            include_details=not args.summary,
            include_decl_comments=args.decl_comments,
            resolve_labels=args.labels,
            block_filter=bf,
        )
    except (Invalid, MC7Error, SrcError) as exc:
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
