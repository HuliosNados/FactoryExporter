"""CLI tool to export a portable AI Knowledge Pack into `<library>/Chat/<Name>` or custom path.

Generates clean, human-named Markdown files ready for upload into any LLM chat
(ChatGPT, Claude, Gemini, NotebookLM, Open WebUI, etc.) without hashes or UUIDs
in folder or file names.

Strictly read-only on `Catalog/`, `Indexes/`, `Documents/`, `RAW/`, and original
Siemens projects.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

_PACKAGE_ROOT = str(Path(__file__).resolve().parents[1])
if _PACKAGE_ROOT not in sys.path:
    sys.path.insert(0, _PACKAGE_ROOT)

from coordinator.ai_pack import export_ai_pack
from coordinator.mcp_server import LibraryResolver
from coordinator.pack_catalog import CatalogError


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='export_ai_pack.py',
        description=(
            'Export a portable Markdown AI Knowledge Pack from a read-only '
            'Factory Exporter library snapshot (defaults to <library>/Chat/<Name>).'
        ),
    )
    parser.add_argument(
        '--library',
        type=Path,
        default=None,
        help='Explicit path to the Factory Exporter library root.',
    )
    parser.add_argument(
        '--workspace',
        type=Path,
        default=None,
        help='Workspace directory containing config/engineering_library.json.',
    )
    parser.add_argument(
        '--list-systems',
        action='store_true',
        help='Print available systems and projects in the library and exit.',
    )
    parser.add_argument(
        '--system',
        type=str,
        default=None,
        help='System display name or system_id UUID to export (single pack).',
    )
    parser.add_argument(
        '--project',
        action='append',
        default=None,
        help='Project display name or project_pack_id UUID to export.',
    )
    parser.add_argument(
        '--index-id',
        type=str,
        default=None,
        help='Explicit index snapshot UUID (defaults to active index).',
    )
    parser.add_argument(
        '--mode',
        choices=('light', 'single', 'full'),
        default='full',
        help='Export layout: "full" (3-layer AI pack <=15 files with prompt) or "light"/"single" (1 .md file).',
    )
    parser.add_argument(
        '--max-mb',
        type=float,
        default=100.0,
        help='Total size budget in MiB (default: 100).',
    )
    parser.add_argument(
        '--max-files',
        type=int,
        default=15,
        help='Maximum total files in "full" mode (default: 15).',
    )
    parser.add_argument(
        '--attach-source-pdfs',
        action='store_true',
        help='In "full" mode, also copy verified original .pdf files within --max-files and --max-mb.',
    )
    parser.add_argument(
        '--destination',
        '-o',
        type=Path,
        default=None,
        help='Output folder (defaults to <library>/Chat/<CleanName> with a suffix on conflict).',
    )
    parser.add_argument(
        '--notes',
        type=Path,
        default=None,
        help='Optional UTF-8 Markdown file with extra engineer notes.',
    )
    parser.add_argument(
        '--no-pdf',
        action='store_true',
        help='Skip linked PDF schematic exports.',
    )
    parser.add_argument(
        '--no-pdf-fulltext',
        action='store_true',
        help='Export only schematic TOC and indexes without full PDF page text.',
    )
    parser.add_argument(
        '--manifest',
        action='store_true',
        help='Also write manifest.json alongside generated Markdown files.',
    )
    parser.add_argument(
        '--overwrite',
        action='store_true',
        help='Replace unchanged files previously exported by the same scope.',
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    resolver = LibraryResolver(
        library_path=args.library,
        workspace_path=args.workspace,
    )
    try:
        catalog, source = resolver.get_catalog()
    except CatalogError as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 2

    if args.list_systems:
        systems = catalog.list_systems()
        projects = catalog.list_projects()
        print(f'Library: {catalog.root} (via {source}, id={catalog.library_id})')
        print(f'\nSystems ({len(systems)}):')
        for s in systems:
            members = s.get('member_project_pack_ids') or []
            print(f'  - {s["display_name"]}  [{s["system_id"]}]  ({len(members)} projects)')
        print(f'\nProjects ({len(projects)}):')
        for p in projects:
            print(f'  - {p["display_name"]}  [{p["environment"]}]  {p["project_pack_id"]}')
        return 0

    notes_text = None
    if args.notes is not None:
        notes_text = args.notes.read_text(encoding='utf-8-sig')

    include_fulltext = False if args.no_pdf_fulltext else None

    try:
        manifest = export_ai_pack(
            catalog,
            args.destination,
            system=args.system,
            projects=args.project,
            index_id=args.index_id,
            mode=args.mode,
            max_bytes=max(1024, int(args.max_mb * 1024 * 1024)),
            max_files=max(1, int(args.max_files)),
            include_pdf=not args.no_pdf,
            include_pdf_fulltext=include_fulltext,
            attach_source_pdfs=bool(args.attach_source_pdfs),
            notes_text=notes_text,
            overwrite=args.overwrite,
            write_manifest=args.manifest,
        )
    except (OSError, ValueError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 1

    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
