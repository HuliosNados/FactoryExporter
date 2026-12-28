"""Root `.s7p` header, POM `link.lnk`, and `CExtRefShelf` XML reader (SPEC-02-06/07).

Covers:
  - `.s7p` RAW_LE_2200 discriminator detection (<= 0x2200 in v1 scoped profile).
    Rejects `45VL` magic and discriminators > 0x2200 as `OUT_OF_SCOPE_SPECIAL`.
  - Root `link.lnk` KNIL chain starting at byte offset 0x200.
  - External reference XML audit (`s7proxy.xml`, `s7stub.xml`, `s7envref.xml`,
    `s7pltref.xml`): empty files (0 children) are valid; any non-empty XML
    emits `UNRESOLVED` + `INCOMPLETE_GRAPH` (0/61 corpus samples).
"""

from __future__ import annotations

import struct
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from .knil import parse_knil_chain
from .models import (
    EXTREF_XML_MAP,
    KNIL_PAGE_SIZE,
    S7P_V1_MAX_DISCRIMINATOR,
    Diagnostic,
    KnilChain,
)


def find_child_ci(parent: Path, name: str) -> Path | None:
    """Return a direct child matching `name` case-insensitively, or None."""
    if not parent.is_dir():
        return None
    target = name.lower()
    for child in parent.iterdir():
        if child.name.lower() == target:
            return child
    return None


def resolve_ci(base: Path, *parts: str) -> Path | None:
    """Resolve relative path components ignoring filesystem case."""
    cur = base
    for part in parts:
        nxt = find_child_ci(cur, part)
        if nxt is None:
            return None
        cur = nxt
    return cur


def parse_s7p_header(s7p_path: Path) -> dict[str, Any]:
    """Parse Classic `.s7p` root header and classify format compatibility."""
    data = s7p_path.read_bytes()
    if len(data) < 8:
        return {
            "format_mode": "CORRUPT_HEADER",
            "discriminator": 0,
            "knil_offset": KNIL_PAGE_SIZE,
            "statuses": ["CORRUPT_DBF_OR_MEMO"],
        }
    if data[:4] == b"45VL":
        return {
            "format_mode": "OUT_OF_SCOPE_45VL",
            "discriminator": struct.unpack_from("<I", data, 4)[0],
            "knil_offset": KNIL_PAGE_SIZE,
            "statuses": ["OUT_OF_SCOPE_SPECIAL", "INCOMPLETE_GRAPH"],
        }

    # Check the established v1 marker pattern (RAW_LE_2200: marker <= 0x2200).
    marker_idx = data.find(b"\x00\x22\x00\x00")
    if marker_idx == -1:
        disc = struct.unpack_from("<I", data, 0)[0]
        if disc > S7P_V1_MAX_DISCRIMINATOR:
            return {
                "format_mode": "OUT_OF_SCOPE_HIGH_DISC",
                "discriminator": disc,
                "knil_offset": KNIL_PAGE_SIZE,
                "statuses": ["OUT_OF_SCOPE_SPECIAL", "INCOMPLETE_GRAPH"],
            }
        return {
            "format_mode": "RAW_LE_2200",
            "discriminator": disc,
            "knil_offset": KNIL_PAGE_SIZE,
            "statuses": [],
        }

    return {
        "format_mode": "RAW_LE_2200",
        "discriminator": S7P_V1_MAX_DISCRIMINATOR,
        "marker_offset": marker_idx,
        "knil_offset": KNIL_PAGE_SIZE,
        "statuses": [],
    }


def read_pom_links(project_dir: Path, start_offset: int = KNIL_PAGE_SIZE) -> tuple[KnilChain, list[Diagnostic]]:
    """Read root POM links from `<project_dir>/link.lnk`."""
    diags: list[Diagnostic] = []
    lnk_path = find_child_ci(project_dir, "link.lnk")
    if lnk_path is None or not lnk_path.is_file():
        diags.append(
            Diagnostic("MISSING_FILE_AT_PROVEN_PATH", "link.lnk", "Root POM link.lnk missing")
        )
        return KnilChain(statuses=["MISSING_FILE_AT_PROVEN_PATH"]), diags

    chain = parse_knil_chain(lnk_path.read_bytes(), start_offset, allow_zero_oid_root=False)
    for code in chain.statuses:
        diags.append(Diagnostic(code, str(lnk_path.name), chain.detail or code))
    return chain, diags


def read_extref_xmls(project_dir: Path) -> tuple[dict[str, int], list[Diagnostic]]:
    """Audit the four CExtRefShelf XML files (SPEC-02-07, OBJ_K3_02).

    Returns `(filename -> child_count, diagnostics)`. Any non-empty XML emits
    `UNRESOLVED` + `INCOMPLETE_GRAPH` because non-empty API materialization
    was not present in the 61-project corpus.
    """
    counts: dict[str, int] = {}
    diags: list[Diagnostic] = []
    for _type_id, fname in sorted(EXTREF_XML_MAP.items()):
        path = find_child_ci(project_dir, fname)
        if path is None or not path.is_file():
            continue
        try:
            root = ET.fromstring(path.read_bytes())
        except ET.ParseError as exc:
            diags.append(Diagnostic("UNRESOLVED", fname, f"XML parse error: {exc}"))
            diags.append(Diagnostic("INCOMPLETE_GRAPH", fname, "Unparseable CExtRefShelf XML"))
            continue
        child_count = len(list(root))
        counts[fname] = child_count
        if child_count > 0:
            diags.append(
                Diagnostic(
                    "UNRESOLVED",
                    fname,
                    f"Non-empty CExtRefShelf XML ({child_count} children) outside verified corpus",
                )
            )
            diags.append(Diagnostic("INCOMPLETE_GRAPH", fname, "Non-empty CExtRefShelf XML"))
    return counts, diags
