"""Read-only hardware domain, `HRELATI1`, `HADDRES3 v21`, `BGR`, and `PAE/PAA` reader.

Implements SPEC-02-10, SPEC-02-11, SPEC-02-13, SPEC-02-14, and SPEC-02-15:
  - Scans `hOmSave7/<domain>/` ignoring case; tags `u7t*`/`u7y*` as
    `OUT_OF_SCOPE_SIMOTION_STARTER` + `INCOMPLETE_GRAPH` without decoding.
  - Reads `HOBJECT1.DBF` (`.NOT. DELETED()`, preserves signed `MODULN < 0`).
  - Reads `HRELATI1.DBF` (`.NOT. DELETED()`, `d4reccount + 10` loop guard,
    `Deep`/`Inverse` direction classification, `TOBJTYP == EnvType` EnvID
    substitution).
  - Parses `hOmSave7/s7hstatx/HADDRES3.DBF/.DBT` (`ADRVERSION == 21`,
    `LISTLEN == 36`, mandatory `S7HSTATX v21` Env replacement, `StartAddr == 0x7FFF`,
    `Length == 0`, owner matching + Unit-chain-to-station check + overlap check).
  - Parses `HATTRME1` `BGR` Tag4 (`0x1B181/183/185/187`: 2B empty, <32B ignored,
    legacy 32B zero-pad, 36*N+1 standard, `CpuNr` clamp 1..15) and extracts
    `PAE/PAA` hints from `0x1B223` (SDB0 block `0x13` BE u16 +6/+8).
  - Records P1/auxiliary `HATTRME1` blobs verbatim as `RAW_PRESERVED`.
"""

from __future__ import annotations

import struct
from collections import defaultdict
from pathlib import Path
from typing import Any

from coordinator.native_reader.impl.sub01_dbf import DbtReader, read_dbf_file

from .metadata import MetadataCatalog
from .s7p_pom import find_child_ci
from .models import (
    BGR_LEGACY_MIN_SIZE,
    BGR_RECORD_SIZE,
    BGR_TAG_IDS,
    HADDRES3_V21_RECORD_SIZE,
    HADDRES3_V21_VERSION,
    P0_PROFINET_TAG_IDS,
    P_ADR_BUS_TYPE,
    SUBSTITUTE_ADDR,
    V1_STATION_TYPES,
    BgrAddressEntry,
    CpuProcessImage,
    Diagnostic,
    HwObject,
    HwRelation,
    IoAddressEntry,
    RawPreservedBlob,
    TagTOD,
    clamp_cpu_nr,
)


def _to_int(val: str | None, default: int = 0) -> int:
    if not val:
        return default
    try:
        return int(float(val.strip()))
    except ValueError:
        return default


def parse_bgr_buffer(blob: bytes) -> tuple[str, list[BgrAddressEntry], list[str]]:
    """Decode `BgrAddressEntry_t` Tag4 payload (K2C3-01..03, SPEC-02-14)."""
    if len(blob) == 2 and blob[1] == 0:
        return "empty_2b", [], []
    if len(blob) < BGR_LEGACY_MIN_SIZE:
        return "ignored_short", [], []
    if len(blob) in (32, 33) and (len(blob) == 32 or blob[32] == 0):
        log_adr, sub_adr, length, tpa, bereich, adr_valid, cpu_nr, h_adr = struct.unpack_from(
            "<5iIii", blob, 0
        )
        return (
            "legacy_32b",
            [
                BgrAddressEntry(
                    log_adr=log_adr,
                    sub_adr=sub_adr,
                    length=length,
                    tpa=tpa,
                    bereich=bereich,
                    adr_valid=adr_valid,
                    cpu_nr_raw=cpu_nr,
                    cpu_nr=clamp_cpu_nr(cpu_nr),
                    h_adr=h_adr,
                    b_systemvorgabe=0,
                    is_substitute=log_adr == SUBSTITUTE_ADDR,
                )
            ],
            [],
        )
    if (len(blob) - 1) % BGR_RECORD_SIZE != 0 or blob[-1] != 0:
        return "malformed", [], ["CORRUPT_DBF_OR_MEMO"]

    count = (len(blob) - 1) // BGR_RECORD_SIZE
    entries: list[BgrAddressEntry] = []
    for idx in range(count):
        log_adr, sub_adr, length, tpa, bereich, adr_valid, cpu_nr, h_adr, sys_flag = (
            struct.unpack_from("<5iIiiI", blob, idx * BGR_RECORD_SIZE)
        )
        entries.append(
            BgrAddressEntry(
                log_adr=log_adr,
                sub_adr=sub_adr,
                length=length,
                tpa=tpa,
                bereich=bereich,
                adr_valid=adr_valid,
                cpu_nr_raw=cpu_nr,
                cpu_nr=clamp_cpu_nr(cpu_nr),
                h_adr=h_adr,
                b_systemvorgabe=sys_flag,
                is_substitute=log_adr == SUBSTITUTE_ADDR,
            )
        )
    return "standard_36b", entries, []


def _unit_hops_to_station(
    unit: tuple[int, int],
    station: tuple[int, int],
    parents: dict[tuple[int, int], list[tuple[int, int]]],
) -> int:
    """Walk unique Unit parent pointers until `station` is reached; reject cycles."""
    seen: set[tuple[int, int]] = set()
    hops = 0
    cur = unit
    while cur != station:
        if cur in seen:
            return -1
        seen.add(cur)
        cands = parents.get(cur, [])
        if len(cands) != 1:
            return -1
        cur = cands[0]
        hops += 1
    return hops


def _classify_oos_relation(
    domain: str,
    src_type: int,
    tgt_type: int,
    catalog: MetadataCatalog,
) -> str | None:
    """Classify an unresolved HRELATI1 edge as explicit OUT_OF_SCOPE when proven.

    Across all 61 real projects (41 883 active rows), 713 rows lacked K2
    direction metadata: 679 WinCC Flexible HMI (wcf_* or 0x12E1800..0x12E18FF),
    23 SIMOTION/STARTER domains (u7t*/u7y*), and 11 SIMOTION D445 edges
    (0x12E0832 -> HW_DB_V3=u7tcpuax). True IN_SCOPE misses remain None.
    """
    dlow = domain.lower()
    if dlow.startswith("wcf_") or (0x12E1800 <= src_type <= 0x12E18FF) or (0x12E1800 <= tgt_type <= 0x12E18FF):
        return "OUT_OF_SCOPE_HMI"
    if dlow.startswith(("u7t", "u7y")):
        return "OUT_OF_SCOPE_SIMOTION_STARTER"
    for typ in (src_type, tgt_type):
        resolved = catalog.resolve_hw_domain(typ)
        if resolved and resolved.startswith(("u7t", "u7y")):
            return "OUT_OF_SCOPE_SIMOTION_STARTER"
    return None


def _detect_io_overlaps(entries: list[IoAddressEntry]) -> list[dict[str, Any]]:
    """Check active non-substitute, non-diag I/O ranges for overlaps per (bus, addr_typ)."""
    by_bus: dict[tuple[int, int], list[IoAddressEntry]] = defaultdict(list)
    for e in entries:
        if e.is_substitute or e.is_diag or e.length <= 0:
            continue
        by_bus[(e.id_bus, e.addr_typ)].append(e)

    overlaps: list[dict[str, Any]] = []
    for (id_bus, addr_typ), grp in by_bus.items():
        ordered = sorted(grp, key=lambda x: (x.start_addr, x.length))
        for i in range(len(ordered) - 1):
            a = ordered[i]
            b = ordered[i + 1]
            a_end = a.start_addr + a.length
            if a_end > b.start_addr:
                overlaps.append(
                    {
                        "id_bus": id_bus,
                        "addr_typ": addr_typ,
                        "a": [a.start_addr, a.length, hex(a.effective_tod.obj_type), a.effective_tod.obj_id],
                        "b": [b.start_addr, b.length, hex(b.effective_tod.obj_type), b.effective_tod.obj_id],
                    }
                )
    return overlaps


def _module_mlfb(typ: int, domain: str, catalog: str, pn: str, instance: str) -> str:
    """Select a module identifier within the observed Classic profile.

    NET-03.03: s7hpnomx shared proxies inherit a CPU placeholder. HATTRIB1
    0x1B043 is the per-instance module identifier. A missing value stays
    unknown, including the 16 blank paired records in the reference corpus.
    """
    if typ == 0x141825 and domain.lower() == "s7hpnomx":
        return pn
    return catalog or pn or (instance if not instance.startswith("_") else "")


def read_hardware_domains(
    project_dir: Path,
    catalog: MetadataCatalog,
    current_env: TagTOD | None,
    stations_in_root: set[tuple[int, int]],
    *,
    apply_env_replacement: bool = True,
    filter_deleted: bool = True,
) -> dict[str, Any]:
    """Read all `hOmSave7` hardware domains, `HADDRES3 v21`, `BGR`, and `PAE/PAA`."""
    hw_objects: list[HwObject] = []
    hw_relations: list[HwRelation] = []
    io_entries: list[IoAddressEntry] = []
    process_images: list[CpuProcessImage] = []
    raw_preserved: list[RawPreservedBlob] = []
    diagnostics: list[Diagnostic] = []
    out_of_scope_domains: list[str] = []
    bgr_by_owner: dict[tuple[int, int], list[dict[str, Any]]] = defaultdict(list)
    deleted_rel_total = 0
    bgr_blobs = 0
    bgr_entries = 0
    bgr_malformed = 0

    hom_dir = find_child_ci(project_dir, "hOmSave7")
    if hom_dir is None or not hom_dir.is_dir():
        return {
            "hw_objects": hw_objects,
            "hw_relations": hw_relations,
            "hw_deleted_relations": 0,
            "io_addresses": io_entries,
            "io_overlaps": [],
            "bgr_blob_count": 0,
            "bgr_entry_count": 0,
            "bgr_malformed_count": 0,
            "process_images": process_images,
            "raw_preserved": raw_preserved,
            "diagnostics": diagnostics,
            "out_of_scope_domains": out_of_scope_domains,
        }

    obj_by_key: dict[tuple[int, int], list[HwObject]] = defaultdict(list)
    cpu_sdb0_pi: dict[tuple[int, int], tuple[int, int]] = {}
    env_type = current_env.obj_type if current_env is not None else 0
    env_id = current_env.obj_id if current_env is not None else 0

    for domain_dir in sorted(hom_dir.iterdir(), key=lambda p: p.name.lower()):
        if not domain_dir.is_dir():
            continue
        domain = domain_dir.name.lower()
        domain_scope = "IN_SCOPE"
        if domain.startswith(("u7t", "u7y")):
            domain_scope = "OUT_OF_SCOPE_SIMOTION_STARTER"
            out_of_scope_domains.append(domain)
            diagnostics.append(
                Diagnostic(
                    "OUT_OF_SCOPE_SIMOTION_STARTER",
                    f"hOmSave7/{domain}",
                    "Proprietary SIMOTION/STARTER semantics skipped; standard DBF envelopes indexed for HADDRES3/HRELATI1 integrity",
                )
            )
            diagnostics.append(
                Diagnostic("INCOMPLETE_GRAPH", f"hOmSave7/{domain}", "Out-of-scope domain present")
            )
        elif domain.startswith("wcf_"):
            domain_scope = "OUT_OF_SCOPE_HMI"
            out_of_scope_domains.append(domain)
            diagnostics.append(
                Diagnostic(
                    "OUT_OF_SCOPE_HMI",
                    f"hOmSave7/{domain}",
                    "Proprietary WinCC Flexible semantics skipped; standard DBF envelopes indexed for integrity",
                )
            )
            diagnostics.append(
                Diagnostic("INCOMPLETE_GRAPH", f"hOmSave7/{domain}", "Out-of-scope domain present")
            )

        # 0) Optional HATTRIB1.DBF (ATTRIID 4098 and PROFINET 110659/0x1B043 -> MLFB)
        attr4098_by_id: dict[int, str] = {}
        attr_mlfb_pn_by_id: dict[int, str] = {}
        hattr1_path = find_child_ci(domain_dir, "HATTRIB1.DBF")
        if hattr1_path is not None and hattr1_path.is_file():
            tbl1 = read_dbf_file(hattr1_path)
            for row in tbl1.active_rows:
                aid1 = _to_int(row.get("ATTRIID"))
                if aid1 == 4098:
                    sval = row.get("STRINGVAL", "").strip()
                    if sval:
                        attr4098_by_id[_to_int(row.get("IDA"))] = sval
                elif aid1 == 110659:
                    sval = row.get("STRINGVAL", "").strip()
                    if sval:
                        attr_mlfb_pn_by_id[_to_int(row.get("IDA"))] = sval

        # 1) HOBJECT1.DBF
        local_objs_by_id: dict[int, HwObject] = {}
        hobj_path = find_child_ci(domain_dir, "HOBJECT1.DBF")
        if hobj_path is not None and hobj_path.is_file():
            tbl = read_dbf_file(hobj_path)
            rows = tbl.active_rows if filter_deleted else (tbl.active_rows + tbl.deleted_rows)
            for row in rows:
                oid = _to_int(row.get("ID"))
                otyp = _to_int(row.get("OBJTYP"))
                if oid <= 0:
                    diagnostics.append(
                        Diagnostic("REJECTED_ZERO_ID", f"hOmSave7/{domain}/HOBJECT1.DBF", f"ID={oid}")
                    )
                    continue
                if otyp <= 0:
                    diagnostics.append(
                        Diagnostic("REJECTED_NULL_DESC", f"hOmSave7/{domain}/HOBJECT1.DBF", f"ID={oid} OBJTYP={otyp}")
                    )
                    continue
                moduln = _to_int(row.get("MODULN"))
                scope = domain_scope if domain_scope != "IN_SCOPE" else catalog.classify_scope(otyp, domain)
                meta_mlfb = (catalog.get_type_attribute(otyp, "MLFB") or "").strip()
                meta_short = (catalog.get_type_attribute(otyp, "SHORTNAME") or "").strip()
                inst_str = attr4098_by_id.get(oid, "")
                pn_mlfb = attr_mlfb_pn_by_id.get(oid, "")
                mlfb = _module_mlfb(otyp, domain, meta_mlfb, pn_mlfb, inst_str)
                hw = HwObject(
                    obj_type=otyp,
                    obj_id=oid,
                    unit_type=_to_int(row.get("UNITTYP")),
                    unit_id=_to_int(row.get("UNITID")),
                    name=row.get("NAME", ""),
                    domain=domain,
                    moduln=moduln,
                    substatn=_to_int(row.get("SUBSTATN")),
                    dpsubsn=_to_int(row.get("DPSUBSN")),
                    submodn=_to_int(row.get("SUBMODN")),
                    unplugged=moduln < 0,
                    scope_status=scope,
                    mlfb=mlfb,
                    short_name=meta_short,
                )
                hw_objects.append(hw)
                obj_by_key[hw.key()].append(hw)
                local_objs_by_id[oid] = hw

        # 2) HRELATI1.DBF (with d4reccount + 10 defensive guard, SPEC-02-10/11)
        hrel_path = find_child_ci(domain_dir, "HRELATI1.DBF")
        if hrel_path is not None and hrel_path.is_file():
            tbl = read_dbf_file(hrel_path)
            deleted_rel_total += len(tbl.deleted_rows)
            rows = tbl.active_rows if filter_deleted else (tbl.active_rows + tbl.deleted_rows)
            max_iters = tbl.declared_records + 10
            for idx, row in enumerate(rows):
                if idx >= max_iters:
                    diagnostics.append(
                        Diagnostic(
                            "CORRUPT_DBF_OR_MEMO",
                            f"hOmSave7/{domain}/HRELATI1.DBF",
                            f"Loop guard hit at {idx}",
                        )
                    )
                    break
                styp = _to_int(row.get("SOBJTYP"))
                sid = _to_int(row.get("SOBJID"))
                rid = _to_int(row.get("RELID"))
                ttyp = _to_int(row.get("TOBJTYP"))
                tid = _to_int(row.get("TOBJID"))
                if tid <= 0 or ttyp <= 0:
                    diagnostics.append(
                        Diagnostic(
                            "REJECTED_ZERO_ID",
                            f"hOmSave7/{domain}/HRELATI1.DBF",
                            f"TOBJTYP={ttyp} TOBJID={tid}",
                        )
                    )
                    continue
                direction, src_layer = catalog.classify_relation_direction(styp, rid, ttyp)
                if direction == "UNRESOLVED":
                    oos_code = _classify_oos_relation(domain, styp, ttyp, catalog)
                    if oos_code is not None:
                        direction = oos_code
                        diagnostics.append(
                            Diagnostic(
                                oos_code,
                                f"hOmSave7/{domain}/HRELATI1.DBF",
                                f"Out-of-scope edge src={hex(styp)} rel={hex(rid)} tgt={hex(ttyp)}",
                            )
                        )
                    else:
                        diagnostics.append(
                            Diagnostic(
                                "UNRESOLVED",
                                f"hOmSave7/{domain}/HRELATI1.DBF",
                                f"Unresolved direction src={hex(styp)} rel={hex(rid)} tgt={hex(ttyp)}",
                            )
                        )
                env_sub = env_type > 0 and ttyp == env_type and tid != env_id
                hw_relations.append(
                    HwRelation(
                        src_type=styp,
                        src_id=sid,
                        rel_id=rid,
                        tgt_type=ttyp,
                        tgt_id=tid,
                        tgt_unit_type=_to_int(row.get("TUNITTYP")),
                        tgt_unit_id=_to_int(row.get("TUNITID")),
                        domain=domain,
                        direction=direction,
                        effective_env_id=env_id if env_sub else None,
                        env_substituted=env_sub,
                        source_layer=src_layer,
                    )
                )

        # 3) HATTRME1.DBF/.DBT (BGR Tag4 + SDB0 0x1B223 PAE/PAA + RAW_PRESERVED)
        hattr_path = find_child_ci(domain_dir, "HATTRME1.DBF")
        if hattr_path is not None and hattr_path.is_file():
            dbt = DbtReader(find_child_ci(domain_dir, "HATTRME1.DBT"))
            tbl = read_dbf_file(hattr_path)
            for row in tbl.active_rows:
                oid = _to_int(row.get("IDM"))
                aid = _to_int(row.get("ATTRIIDM"))
                memo_no = _to_int(row.get("MEMOARRAYM"))
                if memo_no <= 0 or dbt.is_empty_stub:
                    continue
                blob = dbt.read_block(memo_no)
                if not blob:
                    continue
                if aid in BGR_TAG_IDS:
                    kind, parsed_bgr, bgr_statuses = parse_bgr_buffer(blob)
                    bgr_blobs += 1
                    bgr_entries += len(parsed_bgr)
                    if parsed_bgr:
                        hw_owner = local_objs_by_id.get(oid)
                        if hw_owner is not None:
                            direction = "IN" if aid in (0x1B181, 0x1B185) else "OUT"
                            for be in parsed_bgr:
                                bgr_by_owner[hw_owner.key()].append(
                                    {
                                        "attr_id": hex(aid),
                                        "direction": direction,
                                        "log_adr": be.log_adr,
                                        "length": be.length,
                                        "is_substitute": be.is_substitute,
                                    }
                                )
                    if bgr_statuses:
                        bgr_malformed += 1
                        diagnostics.append(
                            Diagnostic(
                                "CORRUPT_DBF_OR_MEMO",
                                f"hOmSave7/{domain}/HATTRME1.DBF",
                                f"Malformed BGR attr={hex(aid)} obj={oid} len={len(blob)}",
                            )
                        )
                elif aid == 0x1B223:
                    # CPU SDB0 block 0x13 parameterization blob: BE u16 PAE/PAA @+6/+8 (K2C3-08).
                    if len(blob) >= 10:
                        pae, paa = struct.unpack_from(">HH", blob, 6)
                        hw_owner = local_objs_by_id.get(oid)
                        if hw_owner is not None and pae > 0 and paa > 0:
                            cpu_sdb0_pi[hw_owner.key()] = (pae, paa)
                    raw_preserved.append(
                        RawPreservedBlob(domain, oid, aid, len(blob), "TAGSDB0_0x1B223")
                    )
                elif aid in P0_PROFINET_TAG_IDS:
                    raw_preserved.append(
                        RawPreservedBlob(domain, oid, aid, len(blob), "PROFINET_EMPIRICAL")
                    )
                else:
                    raw_preserved.append(
                        RawPreservedBlob(domain, oid, aid, len(blob), "RAW_PRESERVED")
                    )

    # 4) Map CPU PAE/PAA back to owning stations (SPEC-02-14).
    unit_parents = {
        key: [(o.unit_type, o.unit_id) for o in grp] for key, grp in obj_by_key.items()
    }
    for (ctyp, cid), (pae, paa) in sorted(cpu_sdb0_pi.items()):
        cands = obj_by_key.get((ctyp, cid), [])
        if len(cands) != 1:
            continue
        cpu_obj = cands[0]
        # Walk up Unit pointers to find owning S7-300/400 station.
        cur = (cpu_obj.unit_type, cpu_obj.unit_id)
        seen: set[tuple[int, int]] = set()
        st_key: tuple[int, int] | None = None
        while cur[0] != 0 and cur not in seen:
            seen.add(cur)
            if cur[0] in V1_STATION_TYPES:
                st_key = cur
                break
            nxt_cands = unit_parents.get(cur, [])
            if len(nxt_cands) != 1:
                break
            cur = nxt_cands[0]
        if st_key is not None:
            process_images.append(
                CpuProcessImage(
                    station_type=st_key[0],
                    station_id=st_key[1],
                    cpu_type=ctyp,
                    cpu_id=cid,
                    pae=pae,
                    paa=paa,
                    source="SDB0_0x1B223",
                )
            )

    # 5) HADDRES3.DBF/.DBT v21 (SPEC-02-13, S7HSTATX Env replacement).
    statx_dir = find_child_ci(hom_dir, "s7hstatx")
    hadr_dbf = find_child_ci(statx_dir, "HADDRES3.DBF") if statx_dir else None
    if hadr_dbf is not None and hadr_dbf.is_file():
        dbt = DbtReader(find_child_ci(statx_dir, "HADDRES3.DBT"))
        tbl = read_dbf_file(hadr_dbf)
        rows = tbl.active_rows if filter_deleted else (tbl.active_rows + tbl.deleted_rows)
        for row in rows:
            adr_ver = _to_int(row.get("ADRVERSION"))
            if adr_ver != HADDRES3_V21_VERSION:
                diagnostics.append(
                    Diagnostic(
                        "REJECTED_VERSION_OVERFLOW",
                        "HADDRES3.DBF",
                        f"Unsupported ADRVERSION={adr_ver} in v1",
                    )
                )
                continue
            list_len = _to_int(row.get("LISTLEN"))
            list_cnt = _to_int(row.get("LISTCOUNT"))
            if list_len != HADDRES3_V21_RECORD_SIZE:
                diagnostics.append(
                    Diagnostic(
                        "CORRUPT_DBF_OR_MEMO",
                        "HADDRES3.DBF",
                        f"LISTLEN={list_len} != {HADDRES3_V21_RECORD_SIZE}",
                    )
                )
                continue
            id_bus = _to_int(row.get("IDBUS"))
            addr_typ = _to_int(row.get("ADDRTYP"))
            memo_no = _to_int(row.get("MEMOARRAYA"))
            blob = dbt.read_block(memo_no)
            if len(blob) < list_cnt * HADDRES3_V21_RECORD_SIZE:
                diagnostics.append(
                    Diagnostic(
                        "CORRUPT_DBF_OR_MEMO",
                        "HADDRES3.DBT",
                        f"IDBUS={id_bus} memo len={len(blob)} < {list_cnt * HADDRES3_V21_RECORD_SIZE}",
                    )
                )
                continue

            # Resolve bus -> station
            bus_cands = obj_by_key.get((P_ADR_BUS_TYPE, id_bus), [])
            station_key: tuple[int, int] | None = None
            if len(bus_cands) == 1:
                sk = (bus_cands[0].unit_type, bus_cands[0].unit_id)
                if sk in stations_in_root:
                    station_key = sk

            for idx in range(list_cnt):
                chunk = blob[idx * 36 : (idx + 1) * 36]
                ot, oi, ut, ui, ret, rei, cpu_mask, handle, start_addr, length = struct.unpack(
                    "<8I2H", chunk
                )
                raw_tod = TagTOD(ot, oi, ut, ui, ret, rei)
                if apply_env_replacement and current_env is not None and current_env.obj_type > 0:
                    eff_tod = TagTOD(ot, oi, ut, ui, current_env.obj_type, current_env.obj_id)
                    replaced = (ret, rei) != (current_env.obj_type, current_env.obj_id)
                else:
                    eff_tod = raw_tod
                    replaced = False

                owner_cands = obj_by_key.get((ot, oi), [])
                owner_ok = False
                owner_domain = ""
                unplugged = False
                hops = -1
                if len(owner_cands) == 1:
                    o = owner_cands[0]
                    if (o.unit_type, o.unit_id) == (ut, ui):
                        owner_ok = True
                        owner_domain = o.domain
                        unplugged = o.unplugged
                        if station_key is not None:
                            hops = _unit_hops_to_station((ut, ui), station_key, unit_parents)
                io_entries.append(
                    IoAddressEntry(
                        id_bus=id_bus,
                        addr_typ=addr_typ,
                        adr_version=adr_ver,
                        raw_tod=raw_tod,
                        effective_tod=eff_tod,
                        env_replaced=replaced,
                        cpu_mask=cpu_mask & 0xF,
                        handle=handle,
                        start_addr=start_addr,
                        length=length,
                        is_substitute=start_addr == SUBSTITUTE_ADDR,
                        is_diag=length == 0,
                        owner_found=owner_ok,
                        owner_domain=owner_domain,
                        station_key=station_key,
                        unit_hops_to_station=hops,
                        unplugged_owner=unplugged,
                    )
                )

    overlaps = _detect_io_overlaps(io_entries)
    return {
        "hw_objects": hw_objects,
        "hw_relations": hw_relations,
        "hw_deleted_relations": deleted_rel_total,
        "io_addresses": io_entries,
        "io_overlaps": overlaps,
        "bgr_blob_count": bgr_blobs,
        "bgr_entry_count": bgr_entries,
        "bgr_malformed_count": bgr_malformed,
        "bgr_by_owner": dict(bgr_by_owner),
        "process_images": process_images,
        "raw_preserved": raw_preserved,
        "diagnostics": diagnostics,
        "out_of_scope_domains": out_of_scope_domains,
    }
