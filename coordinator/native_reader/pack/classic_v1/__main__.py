"""CLI entry point for the unified experimental Classic v1 NativeReader (`PACK`).

Supports reading either:
- a full `.s7p` project (`--project --meta-root --ser-file`) across Subsystems 01–12, or
- a standalone `ombstx/offline/<hex>` folder (`--folder`) across Subsystems 04, 06–12.

Read-only safety: rejects writing `--output` inside project or metadata source
directories, and always serializes strict RFC 8259 JSON (`allow_nan=False`).
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from .contract import (
    FROZEN_BASELINE,
    PROFILE_ID,
    READER_STATUS,
    SCHEMA_ID,
    SCHEMA_VERSION,
    SCOPE_BOUNDARIES,
    SUBSYSTEM_MANIFEST,
    VALID_LANGS,
    VALID_MODES,
    PackError,
    ReadOptions,
    check_safe_output_path,
    dumps_strict_json,
    parse_block_spec,
)
from .reader import ClassicV1Reader, read_folder


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m pack.classic_v1",
        description="Read a STEP 7 Classic project (.s7p) or offline folder via unified Classic v1 PACK.",
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--project", type=Path, help="Path to target .s7p file (Subsystems 01–12).")
    target.add_argument("--folder", type=Path, help="Path to standalone ombstx/offline/<hex> folder (Sub 04, 06–12).")

    parser.add_argument("--meta-root", type=Path, help="Path to S7METS catalog dir (required with --project).")
    parser.add_argument("--ser-file", type=Path, help="Path to 366_S7ser.dat (required with --project).")
    parser.add_argument("--mode", choices=VALID_MODES, default="standard", help="Output detail preset.")
    parser.add_argument("--lang", choices=VALID_LANGS, default="EN", help="STL mnemonic language.")
    parser.add_argument("--folder-hex", type=str, default=None, help="Filter one offline folder hex ID in --project mode.")
    parser.add_argument("--block", type=str, default=None, help="Read one block, e.g. FC101, DB50, OB1.")
    parser.add_argument("--db-values", action="store_true", help="Include source-tagged DB_IMAGE/SSB_INIT leaf values.")
    parser.add_argument("--lad-trees", action="store_true", help="Include canonical LAD/FBD expression trees.")
    parser.add_argument("--source-text", action="store_true", help="Include s7asrcom AWL/SCL file contents.")
    parser.add_argument("--no-roundtrip", action="store_true", help="Skip LAD/FBD round-trip/idempotence verification.")
    parser.add_argument("--non-strict", action="store_true", help="Collect diagnostics instead of failing fast.")
    parser.add_argument("--output", type=Path, default=None, help="Write deterministic strict JSON to this file.")
    parser.add_argument("--compact", action="store_true", help="Emit single-line compact JSON.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    overrides: dict = {
        "lang": args.lang,
        "strict": not args.non_strict,
    }
    if args.db_values:
        overrides["include_db_values"] = True
    if args.lad_trees:
        overrides["include_lad_trees"] = True
    if args.source_text:
        overrides["include_source_text"] = True
    if args.no_roundtrip:
        overrides["verify_roundtrip"] = False
    if args.folder_hex:
        overrides["folder_filter"] = args.folder_hex
    if args.block:
        overrides["block_filter"] = parse_block_spec(args.block)

    opts = ReadOptions.for_mode(args.mode, **overrides)

    if args.project is not None:
        if args.meta_root is None or args.ser_file is None:
            parser.error("--project requires --meta-root and --ser-file")
        forbidden = [args.project, args.meta_root, args.ser_file]
        if args.output is not None:
            check_safe_output_path(args.output, forbidden)
        reader = ClassicV1Reader(args.meta_root, args.ser_file)
        if args.block:
            kind, num = parse_block_spec(args.block)
            payload = reader.read_block(
                args.project,
                kind,
                num,
                folder_hex=args.folder_hex,
                options=opts,
            )
        else:
            payload = reader.read_project(args.project, options=opts)
    else:
        if args.folder_hex:
            parser.error("--folder-hex applies only with --project")
        if args.output is not None:
            check_safe_output_path(args.output, [args.folder])
        folder_data = read_folder(args.folder, options=opts)
        payload = {
            "schema": SCHEMA_ID,
            "schema_version": SCHEMA_VERSION,
            "profile": PROFILE_ID,
            "reader_status": READER_STATUS,
            "frozen_baseline": FROZEN_BASELINE,
            "options": opts.to_dict(),
            "provenance": {
                "folder": args.folder.name,
                "subsystems": SUBSYSTEM_MANIFEST,
                "boundaries": SCOPE_BOUNDARIES,
            },
            "folder": folder_data,
        }

    text = dumps_strict_json(payload, indent=None if args.compact else 2)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
        print(f"PACK-CLASSIC-V1 OK ({args.mode}): -> {args.output}")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except PackError as exc:
        print(f"PACK ERROR: {exc}", file=sys.stderr)
        raise SystemExit(2)
