"""Offline Resource (`RES 0x144101`) and Program Folder (`S7B 0x116001`) readers.

Implements SPEC-02-08 and SPEC-02-09:
  - `hrs/s7resoff.dbf` + `hrs/linkhrs.lnk`:
      * Filters `.NOT. DELETED()` (byte `0x2A`) BEFORE reading `RSRVD4_L` because
        3 deleted rows in the 61-project corpus collide with active offsets.
      * Rejects `ID <= 0` (`REJECTED_ZERO_ID`) and `INTVERSION > 9999`
        (`REJECTED_VERSION_OVERFLOW`, S7hrsomqx!0x1000CBE0).
      * Allows proven valid standalone root back-link (ObjType=0x112001, ObjID=0).
  - `ombstx/offline/bstcntof.dbf` + `ombstx/offline/<ID:08x>/links.lnk`:
      * Uses `LINK_ID` as the exact starting byte offset (9/212 active folders
        have `LINK_ID != 0x200`).
      * Indexes presence of `BAUSTEIN.DBF`, `SUBBLK.DBF`, `YDBs/SYMLISTS.DBF`,
        and `YDBs/YLNKLIST.DBF` for downstream Subsystems 04 and 05.
"""

from __future__ import annotations

from pathlib import Path

from coordinator.native_reader.impl.sub01_dbf import read_dbf_file

from .knil import parse_knil_chain
from .s7p_pom import find_child_ci, resolve_ci
from .models import MAX_RES_INTVERSION, Diagnostic, ResEntry, S7bFolder


def _safe_int(val: str | None, default: int = 0) -> int:
    if not val:
        return default
    try:
        return int(val.strip())
    except ValueError:
        return default


def read_res_offline(
    project_dir: Path,
    *,
    filter_deleted: bool = True,
) -> tuple[list[ResEntry], int, int, list[Diagnostic]]:
    """Read offline `s7resoff.dbf` (`0x144101`) and follow `hrs/linkhrs.lnk`."""
    entries: list[ResEntry] = []
    diags: list[Diagnostic] = []
    res_dbf = resolve_ci(project_dir, "hrs", "s7resoff.dbf")
    res_lnk = resolve_ci(project_dir, "hrs", "linkhrs.lnk")
    if res_dbf is None or not res_dbf.is_file():
        return entries, 0, 0, diags

    table = read_dbf_file(res_dbf)
    deleted_count = len(table.deleted_rows)
    lnk_bytes = res_lnk.read_bytes() if (res_lnk is not None and res_lnk.is_file()) else None

    active_offsets = {
        _safe_int(r.get("RSRVD4_L"))
        for r in table.active_rows
        if _safe_int(r.get("RSRVD4_L")) > 0
    }
    collisions = sum(
        1 for r in table.deleted_rows if _safe_int(r.get("RSRVD4_L")) in active_offsets
    )

    rows_to_read = table.active_rows if filter_deleted else (table.active_rows + table.deleted_rows)
    for row in rows_to_read:
        rid = _safe_int(row.get("ID"))
        name = row.get("NAME", "")
        hw_type = row.get("HWTYPE", "")
        int_ver = _safe_int(row.get("INTVERSION"))
        rsrvd4 = _safe_int(row.get("RSRVD4_L"))
        statuses: list[str] = []

        if rid <= 0:
            statuses.append("REJECTED_ZERO_ID")
            diags.append(Diagnostic("REJECTED_ZERO_ID", "s7resoff.dbf", f"ID={rid}"))
        if int_ver > MAX_RES_INTVERSION:
            statuses.append("REJECTED_VERSION_OVERFLOW")
            diags.append(
                Diagnostic(
                    "REJECTED_VERSION_OVERFLOW",
                    "s7resoff.dbf",
                    f"ID={rid} INTVERSION={int_ver} > {MAX_RES_INTVERSION}",
                )
            )

        links = []
        if rsrvd4 > 0:
            if lnk_bytes is None:
                statuses.append("MISSING_FILE_AT_PROVEN_PATH")
                diags.append(
                    Diagnostic("MISSING_FILE_AT_PROVEN_PATH", "hrs/linkhrs.lnk", f"RES ID={rid}")
                )
            else:
                chain = parse_knil_chain(lnk_bytes, rsrvd4, allow_zero_oid_root=True)
                links = chain.records
                for code in chain.statuses:
                    statuses.append(code)
                    diags.append(Diagnostic(code, "hrs/linkhrs.lnk", f"RES ID={rid}: {chain.detail}"))

        entries.append(
            ResEntry(
                res_id=rid,
                name=name,
                hw_type=hw_type,
                int_version=int_ver,
                rsrvd4_offset=rsrvd4,
                links=links,
                statuses=statuses,
            )
        )

    return entries, deleted_count, collisions, diags


def read_s7b_folders(
    project_dir: Path,
    *,
    filter_deleted: bool = True,
) -> tuple[list[S7bFolder], int, list[Diagnostic]]:
    """Read offline program folders (`bstcntof.dbf`, `0x116001` mode3) and `links.lnk`."""
    folders: list[S7bFolder] = []
    diags: list[Diagnostic] = []
    bst_dbf = resolve_ci(project_dir, "ombstx", "offline", "bstcntof.dbf")
    if bst_dbf is None or not bst_dbf.is_file():
        return folders, 0, diags

    offline_dir = bst_dbf.parent
    ydbs_dir = resolve_ci(project_dir, "YDBs")
    has_symlists = bool(ydbs_dir and find_child_ci(ydbs_dir, "SYMLISTS.DBF"))
    has_ylnklist = bool(ydbs_dir and find_child_ci(ydbs_dir, "YLNKLIST.DBF"))

    table = read_dbf_file(bst_dbf)
    deleted_count = len(table.deleted_rows)
    rows_to_read = table.active_rows if filter_deleted else (table.active_rows + table.deleted_rows)

    for row in rows_to_read:
        fid = _safe_int(row.get("ID"))
        name = row.get("NAME", "")
        link_id = _safe_int(row.get("LINK_ID"))
        statuses: list[str] = []
        if fid <= 0:
            statuses.append("REJECTED_ZERO_ID")
            diags.append(Diagnostic("REJECTED_ZERO_ID", "bstcntof.dbf", f"Folder ID={fid}"))
            folders.append(S7bFolder(folder_id=fid, name=name, link_id=link_id, statuses=statuses))
            continue

        fdir = find_child_ci(offline_dir, f"{fid:08x}")
        links = []
        has_baustein = False
        has_subblk = False
        if fdir is not None and fdir.is_dir():
            has_baustein = find_child_ci(fdir, "BAUSTEIN.DBF") is not None
            has_subblk = find_child_ci(fdir, "SUBBLK.DBF") is not None
            if link_id > 0:
                lnk = find_child_ci(fdir, "links.lnk")
                if lnk is None or not lnk.is_file():
                    statuses.append("MISSING_FILE_AT_PROVEN_PATH")
                    diags.append(
                        Diagnostic(
                            "MISSING_FILE_AT_PROVEN_PATH",
                            f"ombstx/offline/{fid:08x}/links.lnk",
                            f"LINK_ID={link_id}",
                        )
                    )
                else:
                    chain = parse_knil_chain(lnk.read_bytes(), link_id, allow_zero_oid_root=False)
                    links = chain.records
                    for code in chain.statuses:
                        statuses.append(code)
                        diags.append(
                            Diagnostic(
                                code,
                                f"ombstx/offline/{fid:08x}/links.lnk",
                                f"Folder {fid}: {chain.detail}",
                            )
                        )

        folders.append(
            S7bFolder(
                folder_id=fid,
                name=name,
                link_id=link_id,
                links=links,
                has_baustein=has_baustein,
                has_subblk=has_subblk,
                has_symlists=has_symlists,
                has_ylnklist=has_ylnklist,
                statuses=statuses,
            )
        )

    return folders, deleted_count, diags
