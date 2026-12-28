"""CLI for experimental Subsystem 08 dependency, timestamp, and version-gate reader.

Emits one strictly valid JSON line per block (`allow_nan=False`). A nonzero exit
code invalidates any partial stdout output.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from coordinator.native_reader.impl.sub06_ssb import Invalid
from . import DepsError, read_folder


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="ombstx/offline/<FolderID>")
    parser.add_argument("--block", help="Filter to one block, e.g. DB8, DB41, FB1646")
    parser.add_argument(
        "--diagnostic",
        action="store_true",
        help="Non-strict mode: preserve raw payloads on unsupported/corrupt lists or ADDINFO",
    )
    args = parser.parse_args()
    matches = 0
    try:
        report = read_folder(args.folder, strict=not args.diagnostic)
        for block in report["blocks"]:
            key = f"{block['kind']}{block['number']}"
            if args.block and key != args.block.upper():
                continue
            matches += 1
            print(json.dumps(block, separators=(",", ":"), allow_nan=False))
    except (Invalid, DepsError) as exc:
        print(exc, file=sys.stderr)
        return 1

    if args.block and matches != 1:
        print(f"{matches} matches for {args.block}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
