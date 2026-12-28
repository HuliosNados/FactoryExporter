"""CLI for experimental Subsystem 07 layout, init, and DB value inspection.

Emits one strictly valid JSON line per block (`allow_nan=False`, per SPEC L09).
A nonzero exit code invalidates any partial stdout output.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from coordinator.native_reader.impl.sub06_ssb import Invalid
from . import LayoutError, extract_db_values, read_folder


def _json_safe_record(record: dict, *, include_values: bool, max_leaves: int) -> dict:
    image = record.pop("image_bytes", None)
    ssb = record.pop("ssb")
    out = dict(record)
    # JSON requires string keys for initializer offset map.
    out["initializers"] = {str(k): v for k, v in record["initializers"].items()}
    if include_values and image is not None and record["layout_status"] == "COMPLETE":
        out["values"] = extract_db_values(record, image, max_leaves=max_leaves)
    if record["layout_status"] == "FAILED":
        # Preserve original SSB without raw bytes field when reporting a failure.
        ssb_copy = dict(ssb)
        text = ssb_copy.pop("text", b"")
        ssb_copy["text_len"] = len(text)
        out["ssb"] = ssb_copy
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="ombstx/offline/<FolderID>")
    parser.add_argument("--block", help="Filter to one block, e.g. DB50, FB13, UDT10")
    parser.add_argument("--values", action="store_true", help="Materialize DB image/init leaf values")
    parser.add_argument("--max-leaves", type=int, default=1_000_000, help="Leaf budget for --values")
    parser.add_argument(
        "--diagnostic",
        action="store_true",
        help="Non-strict mode: preserve SSB on layout/init failure instead of aborting",
    )
    args = parser.parse_args()
    matches = 0
    try:
        for record in read_folder(
            args.folder,
            strict=not args.diagnostic,
            include_image_bytes=args.values,
        ):
            key = f"{record['kind']}{record['number']}"
            if args.block and key != args.block.upper():
                continue
            matches += 1
            payload = _json_safe_record(
                record,
                include_values=args.values,
                max_leaves=args.max_leaves,
            )
            print(json.dumps(payload, separators=(",", ":"), allow_nan=False))
    except (Invalid, LayoutError) as exc:
        print(exc, file=sys.stderr)
        return 1

    if args.block and matches != 1:
        print(f"{matches} matches for {args.block}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
