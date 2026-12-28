"""CLI entry point for the experimental read-only Subsystem 02 reader.

Writes a deterministic JSON snapshot of one `.s7p` project to `--output`.
All paths are supplied via CLI flags (no hardcoded user paths).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[4]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from coordinator.native_reader.impl.sub02_object_model import MetadataCatalog, ObjectModelReader  # noqa: E402


def main() -> int:
    """Parse CLI arguments, read one `.s7p` project, and write normalized JSON."""
    parser = argparse.ArgumentParser(description="Read a Classic .s7p project (Subsystem 02 v1).")
    parser.add_argument("--project", required=True, type=Path, help="Path to target .s7p file.")
    parser.add_argument("--meta-root", required=True, type=Path, help="Path to S7METS catalog dir.")
    parser.add_argument("--ser-file", required=True, type=Path, help="Path to 366_S7ser.dat.")
    parser.add_argument("--output", required=True, type=Path, help="Output JSON path.")
    parser.add_argument(
        "--format",
        choices=("readable", "raw"),
        default="readable",
        help="Output view: 'readable' (grouped by station/module) or 'raw' (full machine view).",
    )
    parser.add_argument("--symbols", action="store_true", help="Attach program symbols to readable JSON.")
    parser.add_argument("--netpro", action="store_true", help="Attach NetPro/PROFINET topology to readable JSON.")
    args = parser.parse_args()
    if (args.symbols or args.netpro) and args.format != "readable":
        parser.error("--symbols and --netpro require --format readable")
    output = args.output.resolve()
    if output.is_relative_to(args.project.resolve().parent) or output == args.ser_file.resolve() or output.is_relative_to(args.meta_root.resolve()):
        parser.error("Choose an output outside project and metadata sources")

    catalog = MetadataCatalog(args.meta_root.resolve(), args.ser_file.resolve())
    reader = ObjectModelReader(catalog)
    model = reader.read_project(args.project.resolve())

    if args.symbols:
        from coordinator.native_reader.impl.sub05_symbols import with_symbols
        payload = with_symbols(model)
    else:
        payload = model.to_readable_dict() if args.format == "readable" else model.to_dict()
    if args.netpro:
        from coordinator.native_reader.impl.sub03_netpro import with_netpro
        payload = with_netpro(model, catalog, view=payload)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"READ-SUB02 OK ({args.format}): {args.project.name} -> {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
