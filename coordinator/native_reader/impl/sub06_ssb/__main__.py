"""Emit one JSON line per block. A nonzero exit invalidates partial output."""
import argparse
import json
from pathlib import Path
import sys

from . import Invalid, read_folder


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="ombstx/offline/<FolderID>")
    parser.add_argument("--block", help="e.g. FB13, DB603, UDT10")
    parser.add_argument("--text-hex", action="store_true", help="include raw group1 text")
    parser.add_argument("--diagnostic", action="store_true", help="report F11/F16 without aborting")
    args = parser.parse_args()
    matches = 0
    try:
        for record in read_folder(args.folder, strict=not args.diagnostic):
            key = record["kind"] + str(record["number"])
            if args.block and key != args.block.upper():
                continue
            matches += 1
            text = record.pop("text")
            record["text_len"] = len(text)
            if args.text_hex:
                record["text_hex"] = text.hex()
            print(json.dumps(record, separators=(",", ":")))
    except Invalid as exc:
        print(exc, file=sys.stderr)
        return 1
    if args.block and matches != 1:
        print(f"{matches} matches for {args.block}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
