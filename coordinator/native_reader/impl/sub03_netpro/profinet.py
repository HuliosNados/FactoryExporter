"""Read-only PROFINET IO, CPnAdrEntry, shared-device, and REL2_TAG MDX reader.

Implements `SPEC-03-10`..`SPEC-03-13` using only Python stdlib, `impl.sub01_dbf`,
and `impl.sub02_object_model`. Zero imports from `research/`.

Binary origin (`research/NET_03_13/CLAIMS.tsv`):
  - `s7hpn69x.dll` Win32 V56 (`a155ee2d8330`): `CPnAdrEntry` (40B), `IsRegistered`
    (1 byte at `+28`), `IsValid` (`LogAdr>=0 && Len>=0`), `IsDiagAddress`
    (`IOType==65`, `64 != DIAG`), `GetIOSystemID` (`DPSUBSN + 46` for `54..69`),
    `GetStationNumber` (`0x1B324` second DWORD), `GetSharedDeviceSubmoduleList`
    (`0x1B60E`), `GetSharedProxyData` (`0x1B70F`).
  - `s7hbdpnx.dll` Win32 V56 (`ecbcb80a3baa`): `0x1B60E` -> `0x14144D` -> `0x1B70F`.
  - `S7HWH73X.dll` (`0b4ab427ae49`): `COMOD::ReadRelations` `REL2_TAG` MDX order.
"""

from __future__ import annotations

import struct
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from coordinator.native_reader.impl.sub01_dbf import DbtReader, read_dbf_file
from coordinator.native_reader.impl.sub02_object_model.models import ProjectObjectModel
from .archive import NetProError

PROFINET_SYSTEM_TYPE = 0x1417B3
SHARED_PROXY_TYPE = 0x141825
SHARED_PROXY_SUB_TYPE = 0x141826
REDIRECT_PROXY_TYPE = 0x141830

ATTR_CPNADR_SUB = 0x1B31F
ATTR_CPNADR_HEAD = 0x1B320
ATTR_DEV_NUMBER = 0x1B324
ATTR_SHARED_LIST = 0x1B60E
ATTR_SHARED_PROXY = 0x1B70F
ATTR_SHARED_ENABLED = 0x1B684
ATTR_SUBMOD_ASSIGNED = 0x1B595
ATTR_PROXY_REAL_TYPE = 0x1B669

_REL2_FIELDS = ("SOBJID", "SOBJTYP", "RELID", "TOBJID", "TOBJTYP", "TUNITID", "TUNITTYP")
_REL2_EXPR = "+".join(f"STR({name},11)" for name in _REL2_FIELDS[:5]).encode("ascii")


def compute_iosystem_number(dpsubsn: int) -> int:
    """Convert PROFINET IO `DPSUBSN` (`54..69`) to displayed system ID (`100..115`)."""
    if not (54 <= dpsubsn <= 69):
        raise NetProError("CORRUPT_IOSYSTEM_OR_DEVNUM", f"DPSUBSN={dpsubsn} outside 54..69")
    return dpsubsn + 46


def parse_device_number_1b324(blob: bytes) -> int:
    """Decode 9-byte `HATTRME1[0x1B324]` (`<IIB>`) PROFINET IO device number."""
    if len(blob) != 9:
        raise NetProError("CORRUPT_IOSYSTEM_OR_DEVNUM", f"0x1B324 len={len(blob)} != 9")
    prefix, number, tail = struct.unpack("<IIB", blob)
    if prefix != 1 or number < 1 or tail != 0:
        raise NetProError("CORRUPT_IOSYSTEM_OR_DEVNUM", f"0x1B324 invalid tuple {(prefix, number, tail)}")
    return number


def parse_cpnadr_container(blob: bytes) -> list[dict[str, Any]]:
    """Decode `HATTRME1[0x1B31F/0x1B320]` (`CPnAdrContainer`, `SPEC-03-11`).

    Strips **exactly one** trailing `0x00` byte (never `.rstrip(b"\\0")`).
    `IsRegistered` reads 1 byte at `+28` (bytes `29..31` opaque).
    `IOType == 64` is explicitly NOT `DIAG` (`IsDiagAddress` checks `== 65`).
    """
    if not blob or blob[-1] != 0:
        raise NetProError("CORRUPT_CPNADR_GEOMETRY", "missing single trailing NUL terminator")
    body = blob[:-1]
    if len(body) < 40 or len(body) % 40 != 0:
        raise NetProError("CORRUPT_CPNADR_GEOMETRY", f"body len={len(body)} not a positive multiple of 40")

    out: list[dict[str, Any]] = []
    for off in range(0, len(body), 40):
        chunk = body[off : off + 40]
        log_adr, bit_adr, length, io_type, sm_type, tpa, alarm_ob = struct.unpack_from("<7i", chunk, 0)
        is_registered = chunk[28] != 0
        subslot, cookie = struct.unpack_from("<2i", chunk, 32)
        is_valid = log_adr >= 0 and length >= 0
        out.append({
            "offset": off,
            "log_adr": log_adr,
            "bit_adr": bit_adr,
            "len": length,
            "io_type": io_type,
            "sm_type": sm_type,
            "tpa": tpa,
            "alarm_ob": alarm_ob,
            "is_registered": is_registered,
            "subslot": subslot,
            "cookie": cookie,
            "is_valid": is_valid,
            "is_in": io_type == 1,
            "is_out": io_type == 2,
            "is_diag": io_type == 65,
        })
    return out


def parse_shared_memo(blob: bytes, aid: int) -> list[tuple[int, int, int]]:
    """Decode saved `0x1B60E` (`<IIB>`) or `0x1B70F` (`<IiI>`) DBT memo (`SPEC-03-12`)."""
    fmt = "<IIB" if aid == ATTR_SHARED_LIST else "<IiI"
    stride = struct.calcsize(fmt)
    if not blob or blob[-1] != 0 or (len(blob) - 1) % stride != 0:
        raise NetProError("SHARED_LIST_STORED_VS_COMPUTED_DELTA", f"{aid:#x} bad memo len={len(blob)}")
    items = list(struct.iter_unpack(fmt, blob[:-1]))
    if aid == ATTR_SHARED_LIST and any(v not in (0, 1) for _, _, v in items):
        raise NetProError("SHARED_LIST_STORED_VS_COMPUTED_DELTA", "0x1B60E flag outside {0,1}")
    if aid == ATTR_SHARED_PROXY and any(v != 0 for _, _, v in items):
        raise NetProError("SHARED_LIST_STORED_VS_COMPUTED_DELTA", "0x1B70F nonzero nested proxy payload")
    if len({(i, j) for i, j, _ in items}) != len(items):
        raise NetProError("SHARED_LIST_STORED_VS_COMPUTED_DELTA", f"{aid:#x} duplicate coordinate")
    return items


def rel2_tag_ordered_relations(dbf_raw: bytes, mdx_raw: bytes) -> list[tuple[int, int, int, int, int, int, int]]:
    """Return active `HRELATI1` rows in `REL2_TAG` MDX leaf order (`SPEC-03-13`).

    Replicates `S7dbihwx` B-tree traversal (1024-byte blocks, 512-byte sector
    addressing, 60-byte slot stride, 55-byte `C` key) without loading DLLs.
    """
    if len(dbf_raw) < 257:
        raise ValueError("HRELATI1.DBF header < 257 bytes")
    count, start, rec_size = struct.unpack_from("<IHH", dbf_raw, 4)
    if start != 257 or rec_size != 78 or len(dbf_raw) < start + count * rec_size:
        raise ValueError("unexpected HRELATI1.DBF geometry")
    for idx, name in enumerate(_REL2_FIELDS):
        fld = dbf_raw[32 + idx * 32 : 64 + idx * 32]
        if fld[:11].split(b"\0")[0] != name.encode("ascii") or fld[11] != ord("N") or fld[16:18] != b"\x0b\x00":
            raise ValueError(f"unexpected HRELATI1 column {name}")

    records: dict[int, tuple[int, int, int, int, int, int, int]] = {}
    keys_by_rec: dict[int, bytes] = {}
    for i in range(count):
        pos = start + i * rec_size
        marker = dbf_raw[pos]
        if marker == ord("*"):
            continue
        if marker != 0x20:
            raise ValueError(f"invalid DBF row marker {marker:#x} at rec {i + 1}")
        vals = tuple(int(dbf_raw[j : j + 11]) for j in range(pos + 1, pos + rec_size, 11))
        if min(vals) < 0 or max(vals) >= (1 << 31):
            raise ValueError(f"HRELATI1 value out of i32 range at rec {i + 1}")
        records[i + 1] = vals  # type: ignore[assignment]
        keys_by_rec[i + 1] = "".join(f"{w:11d}" for w in vals[:5]).encode("ascii")

    if len(mdx_raw) < 600 or mdx_raw[580:589] != b"REL2_TAG\0" or struct.unpack_from("<H", mdx_raw, 22)[0] != 1024:
        raise ValueError("REL2_TAG missing in HRELATI1.MDX")
    hdr_off = struct.unpack_from("<I", mdx_raw, 576)[0] * 512
    hdr = mdx_raw[hdr_off : hdr_off + 1024]
    if (
        len(hdr) != 1024
        or hdr[9] != ord("C")
        or (hdr[8] & 8) != 0
        or struct.unpack_from("<HH", hdr, 12) != (55, 16)
        or struct.unpack_from("<H", hdr, 18)[0] != 60
        or hdr[24:244].split(b"\0")[0] != _REL2_EXPR
        or hdr[245] != 1
        or hdr[762:982].split(b"\0")[0] != b".NOT. DELETED()"
    ):
        raise ValueError("unexpected REL2_TAG header definition")

    root_sector = struct.unpack_from("<I", hdr, 0)[0]
    visited_sectors: set[int] = set()
    ordered_recnos: list[int] = []
    seen_recnos: set[int] = set()

    def walk(sector: int, depth: int) -> None:
        off = sector * 512
        if sector <= 0 or sector in visited_sectors or depth >= 32 or off + 1024 > len(mdx_raw):
            raise ValueError(f"corrupt MDX sector {sector}")
        visited_sectors.add(sector)
        slot_count = struct.unpack_from("<h", mdx_raw, off)[0]
        if not (0 <= slot_count <= 16):
            raise ValueError(f"invalid MDX slot count {slot_count}")
        positions = [off + 8 + 60 * s for s in range(slot_count + 1)]
        ptrs = [struct.unpack_from("<I", mdx_raw, p)[0] for p in positions]
        keys = [mdx_raw[p + 4 : p + 59] for p in positions[:-1]]
        if keys != sorted(keys):
            raise ValueError(f"unsorted MDX keys in sector {sector}")
        if ptrs[-1] != 0:
            for child in ptrs:
                walk(child, depth + 1)
        else:
            for recno, key in zip(ptrs[:-1], keys, strict=True):
                if recno not in records or recno in seen_recnos or keys_by_rec[recno] != key:
                    raise ValueError(f"MDX leaf mismatch for recno {recno}")
                seen_recnos.add(recno)
                ordered_recnos.append(recno)

    walk(root_sector, 0)
    if seen_recnos != set(records):
        raise ValueError("MDX active record coverage mismatch")
    ordered_keys = [keys_by_rec[r] for r in ordered_recnos]
    if ordered_keys != sorted(ordered_keys):
        raise ValueError("global REL2_TAG key order violation")
    return [records[r] for r in ordered_recnos]


def _dbf_rows(path: Path) -> list[dict[str, str]]:
    """Read active DBF rows and reject truncated tables."""
    table = read_dbf_file(path)
    if table.truncated:
        raise ValueError(f"truncated DBF: {path}")
    return table.active_rows


def _classify_list_delta(
    computed: list[tuple[int, int, int]],
    stored: list[tuple[int, int, int]] | None,
) -> tuple[str, str | None]:
    """Compare computed shared list against saved DBT memo without fabricating rows."""
    if stored is None:
        return "absent", None
    if computed == stored:
        return "exact", None
    if Counter(computed) == Counter(stored):
        return "order", "SHARED_LIST_ORDER_DELTA"
    return "different", "SHARED_LIST_STORED_VS_COMPUTED_DELTA"


def read_profinet_extensions(project_dir: Path, model: ProjectObjectModel) -> dict[str, Any]:
    """Read PROFINET IO numbering, `CPnAdrEntry`, proxy types, and shared lists."""
    hdir = project_dir / "hOmSave7"
    statuses: list[str] = []
    warnings: list[dict[str, Any]] = []

    if not hdir.is_dir():
        return {
            "statuses": statuses,
            "warnings": warnings,
            "io_systems": [],
            "io_devices": [],
            "cpnadr_summary": {
                "containers": 0,
                "entries": 0,
                "registered": 0,
                "distinct_registered_targets": 0,
                "redirected_141830": 0,
                "valid_unregistered": 0,
                "invalid": 0,
                "iotype_64_nondiag": 0,
            },
            "shared_devices": [],
            "proxy_type_matches": 0,
        }

    # Index all active HOBJECT1 rows across all hOmSave7 domains (including u7t*).
    owners_by_domain_id: dict[tuple[str, int], int] = {}
    all_objects: dict[tuple[int, int], dict[str, Any]] = {}
    systems_by_key: dict[tuple[int, int], dict[str, Any]] = {}
    raw_devices: dict[tuple[str, int], tuple[tuple[int, int], tuple[int, int], int, int]] = {}
    seen_station_sysnum: set[tuple[tuple[int, int], int]] = set()

    for f in sorted(hdir.glob("*/HOBJECT1.DBF")):
        domain = f.parent.name.lower()
        for r in _dbf_rows(f):
            ot, oid = int(r["OBJTYP"]), int(r["ID"])
            ut, uid = int(r["UNITTYP"]), int(r["UNITID"])
            owners_by_domain_id[domain, oid] = ot
            all_objects[ot, oid] = {
                "obj_type": ot,
                "obj_id": oid,
                "unit_type": ut,
                "unit_id": uid,
                "domain": domain,
                "moduln": int(r["MODULN"] or 0),
                "submodn": int(r["SUBMODN"] or 0),
                "dpsubsn": int(r["DPSUBSN"] or 0),
                "substatn": int(r["SUBSTATN"] or 0),
                "name": r.get("NAME", ""),
            }
            if ot == PROFINET_SYSTEM_TYPE:
                dpsubsn = int(r["DPSUBSN"])
                sys_num = compute_iosystem_number(dpsubsn)
                if (ot, oid) in systems_by_key or ((ut, uid), sys_num) in seen_station_sysnum:
                    raise NetProError("CORRUPT_IOSYSTEM_OR_DEVNUM", f"duplicate IO system {(ot, oid)}")
                seen_station_sysnum.add(((ut, uid), sys_num))
                systems_by_key[ot, oid] = {
                    "system_id": oid,
                    "station_type": hex(ut),
                    "station_id": uid,
                    "station_key": (ut, uid),
                    "dpsubsn": dpsubsn,
                    "io_system_number": sys_num,
                }
            elif ut == PROFINET_SYSTEM_TYPE:
                raw_devices[domain, oid] = ((ot, oid), (ut, uid), int(r["DPSUBSN"]), int(r["SUBSTATN"]))

    # Scan HRELATI1 for reciprocal 141428/141429, 14144E/14144F, 14144D, and MDX order.
    edge_counts: Counter[tuple[int, tuple[int, int], tuple[int, int]]] = Counter()
    fwd_14144e: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)
    rev_14144f: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)
    shared_pairs: dict[tuple[int, int], tuple[int, int]] = {}
    mdx_links: dict[tuple[tuple[int, int], int], list[tuple[int, int]]] = defaultdict(list)

    for f in sorted(hdir.glob("*/HRELATI1.DBF")):
        for r in _dbf_rows(f):
            rid = int(r["RELID"])
            src = (int(r["SOBJTYP"]), int(r["SOBJID"]))
            dst = (int(r["TOBJTYP"]), int(r["TOBJID"]))
            if rid in (0x141428, 0x141429):
                edge_counts[rid, src, dst] += 1
            elif rid == 0x14144E:
                fwd_14144e[src].append(dst)
            elif rid == 0x14144F:
                rev_14144f[src].append(dst)
            elif rid == 0x14144D:
                if src in shared_pairs or src == dst:
                    raise NetProError("CORRUPT_NETPRO_RECIPROCAL_LINK", f"duplicate/self 0x14144D on {src}")
                shared_pairs[src] = dst

        mdx_path = f.with_suffix(".MDX")
        if mdx_path.is_file():
            for sid, st, rid, tid, tt, _, _ in rel2_tag_ordered_relations(f.read_bytes(), mdx_path.read_bytes()):
                if rid in (0x14142B, 0x1413F2, 0x1413F6):
                    mdx_links[(st, sid), rid].append((tt, tid))

    if any(shared_pairs.get(peer) != dev for dev, peer in shared_pairs.items()):
        raise NetProError("CORRUPT_NETPRO_RECIPROCAL_LINK", "asymmetric 0x14144D shared device pair")

    # Build bus lookup from HADDRES3 v21 for CPnAdrEntry registration check.
    bus_by_owner: dict[tuple[int, int], list[tuple[int, int, int]]] = defaultdict(list)
    haddres3 = hdir / "s7hstatx/HADDRES3.DBF"
    if haddres3.is_file():
        bus_dbt = DbtReader(haddres3.with_suffix(".DBT"))
        for r in _dbf_rows(haddres3):
            if (int(r["ADRVERSION"]), int(r["LISTLEN"])) != (21, 36):
                raise NetProError("CORRUPT_CPNADR_GEOMETRY", "unexpected HADDRES3 version/listlen")
            payload = bus_dbt.read_block(int(r["MEMOARRAYA"]))
            for idx in range(int(r["LISTCOUNT"])):
                ot, oid, addr, length = struct.unpack_from("<II24xHH", payload, idx * 36)
                bus_by_owner[ot, oid].append((int(r["ADDRTYP"]), addr, length))

    # Scan HATTRME1 for 0x1B324, 0x1B31F/0x1B320, and saved 0x1B60E/0x1B70F.
    dev_numbers: dict[tuple[str, int], tuple[int, int]] = {}
    saved_shared_memos: dict[tuple[str, int, int], list[tuple[int, int, int]]] = {}
    cpn_counts: Counter[str] = Counter()
    distinct_reg_targets: set[tuple[tuple[int, int], tuple[int, int, int]]] = set()

    for f in sorted(hdir.glob("*/HATTRME1.DBF")):
        domain = f.parent.name.lower()
        dbt = DbtReader(f.with_suffix(".DBT"))
        for r in _dbf_rows(f):
            aid = int(r["ATTRIIDM"])
            idm = int(r["IDM"])
            block = int(r["MEMOARRAYM"])
            if aid == ATTR_DEV_NUMBER:
                if int(r["ATTFORMATM"]) != 4 or (domain, idm) in dev_numbers:
                    raise NetProError("CORRUPT_IOSYSTEM_OR_DEVNUM", f"duplicate/bad 0x1B324 {(domain, idm)}")
                dev_numbers[domain, idm] = (parse_device_number_1b324(dbt.read_block(block)), block)
            elif aid in (ATTR_SHARED_LIST, ATTR_SHARED_PROXY):
                if (domain, idm, aid) in saved_shared_memos:
                    raise NetProError("SHARED_LIST_STORED_VS_COMPUTED_DELTA", f"duplicate memo {(domain, idm, aid)}")
                saved_shared_memos[domain, idm, aid] = parse_shared_memo(dbt.read_block(block), aid)
            elif aid in (ATTR_CPNADR_SUB, ATTR_CPNADR_HEAD):
                if int(r["ATTFORMATM"]) != 4:
                    raise NetProError("CORRUPT_CPNADR_GEOMETRY", f"ATTFORMATM != 4 on {(domain, idm, hex(aid))}")
                owner_key = (owners_by_domain_id[domain, idm], idm)
                entries = parse_cpnadr_container(dbt.read_block(block))
                cpn_counts["containers"] += 1
                cpn_counts["entries"] += len(entries)
                for e in entries:
                    if not e["is_valid"]:
                        cpn_counts["invalid"] += 1
                        if e["is_registered"]:
                            raise NetProError("CORRUPT_CPNADR_GEOMETRY", f"registered invalid CPnAdrEntry on {owner_key}")
                        continue
                    if e["io_type"] == 64:
                        cpn_counts["iotype_64_nondiag"] += 1
                    target = owner_key
                    if owner_key[0] == REDIRECT_PROXY_TYPE:
                        if not (e["io_type"] == 65 and e["is_registered"] and len(fwd_14144e.get(owner_key, ())) == 1):
                            raise NetProError("CORRUPT_CPNADR_GEOMETRY", f"bad 0x141830 redirect on {owner_key}")
                        target = fwd_14144e[owner_key][0]
                        if target == owner_key or rev_14144f.get(target, []).count(owner_key) != 1:
                            raise NetProError("CORRUPT_CPNADR_GEOMETRY", f"non-reciprocal 14144E/14144F on {owner_key}")
                        cpn_counts["redirected_141830"] += 1
                    addr_tuple = (int(e["io_type"] == 2), e["log_adr"], e["len"])
                    expected_hits = 1 if e["is_registered"] else 0
                    if bus_by_owner.get(target, []).count(addr_tuple) != expected_hits:
                        raise NetProError("CORRUPT_CPNADR_GEOMETRY", f"HADDRES3 mismatch on {target} {addr_tuple}")
                    if e["is_registered"]:
                        cpn_counts["registered"] += 1
                        distinct_reg_targets.add((target, addr_tuple))
                    else:
                        cpn_counts["valid_unregistered"] += 1

    if set(raw_devices) != set(dev_numbers):
        raise NetProError("CORRUPT_IOSYSTEM_OR_DEVNUM", "PROFINET device / 0x1B324 coverage mismatch")

    io_devices_out: list[dict[str, Any]] = []
    used_sys_devnum: set[tuple[tuple[int, int], int]] = set()
    for local_key, (dev_key, sys_key, dpsubsn, substatn) in sorted(raw_devices.items()):
        sys_info = systems_by_key[sys_key]
        if dpsubsn != sys_info["dpsubsn"]:
            raise NetProError("CORRUPT_IOSYSTEM_OR_DEVNUM", f"device {dev_key} DPSUBSN mismatch")
        if edge_counts[0x141428, sys_key, dev_key] != 1 or edge_counts[0x141429, dev_key, sys_key] != 1:
            raise NetProError("CORRUPT_NETPRO_RECIPROCAL_LINK", f"missing reciprocal 141428/141429 on {dev_key}")
        dev_num, block = dev_numbers[local_key]
        if (sys_key, dev_num) in used_sys_devnum:
            raise NetProError("CORRUPT_IOSYSTEM_OR_DEVNUM", f"duplicate device number {dev_num} in {sys_key}")
        used_sys_devnum.add((sys_key, dev_num))
        scope = "OUT_OF_SCOPE_STATION_OR_PROXY" if local_key[0].startswith("u7t") else "IN_SCOPE"
        if scope != "IN_SCOPE":
            warnings.append({"code": scope, "device": [hex(dev_key[0]), dev_key[1]], "domain": local_key[0]})
        io_devices_out.append({
            "obj_type": hex(dev_key[0]),
            "obj_id": dev_key[1],
            "key": dev_key,
            "domain": local_key[0],
            "system_id": sys_key[1],
            "io_system_number": sys_info["io_system_number"],
            "station_key": sys_info["station_key"],
            "device_number": dev_num,
            "memo_block": block,
            "substatn": substatn,
            "substatn_matches_1b324": dev_num == substatn,
            "scope": scope,
        })

    # Read HATTARY1 format-0 shared flags (0x1B684, 0x1B595) and format-2 proxy real types (0x1B669).
    hattary_flags: dict[tuple[str, int, int], int] = {}
    proxy_real_types: dict[int, int] = {}
    for f in sorted(hdir.glob("*/HATTARY1.DBF")):
        domain = f.parent.name.lower()
        dbt = DbtReader(f.with_suffix(".DBT"))
        for r in _dbf_rows(f):
            if int(r["LISTLEN"]) != 12:
                continue
            cnt = int(r["COUNT"])
            idy = int(r["IDY"])
            blob = dbt.read_block(int(r["MEMOAARRAY"]))
            if len(blob) < 12 * cnt:
                raise ValueError(f"truncated HATTARY1 memo in {domain}")
            for aid, fmt, val in struct.iter_unpack("<III", blob[: 12 * cnt]):
                if aid in (ATTR_SHARED_ENABLED, ATTR_SUBMOD_ASSIGNED):
                    if fmt != 0 or val not in (0, 1) or (domain, idy, aid) in hattary_flags:
                        raise ValueError(f"bad HATTARY1 flag {(domain, idy, hex(aid))}")
                    hattary_flags[domain, idy, aid] = val
                elif aid == ATTR_PROXY_REAL_TYPE and domain == "s7hpnomx":
                    if fmt != 2 or idy in proxy_real_types:
                        raise ValueError(f"bad 0x1B669 proxy type on {idy}")
                    proxy_real_types[idy] = val

    # Verify 0x1B669 proxy real types across all 0x141825 proxy objects.
    by_unit_slot: dict[tuple[tuple[int, int], int, int], list[dict[str, Any]]] = defaultdict(list)
    for info in all_objects.values():
        by_unit_slot[(info["unit_type"], info["unit_id"]), info["moduln"], info["submodn"]].append(info)

    proxy_matches = 0
    for info in sorted(all_objects.values(), key=lambda x: (x["obj_type"], x["obj_id"])):
        if info["obj_type"] != SHARED_PROXY_TYPE:
            continue
        peer_dev = shared_pairs[info["unit_type"], info["unit_id"]]
        peers = by_unit_slot[peer_dev, info["moduln"], info["submodn"]]
        if len(peers) != 1 or proxy_real_types.get(info["obj_id"]) != peers[0]["obj_type"]:
            raise ValueError(f"0x1B669 proxy real-type mismatch on proxy {info['obj_id']}")
        proxy_matches += 1

    # Reconstruct 1B60E and 1B70F in REL2_TAG MDX order on all paired shared devices.
    shared_devices_out: list[dict[str, Any]] = []
    dev_station_map = {d["key"]: d["station_key"] for d in io_devices_out}
    for dev_key in sorted(shared_pairs):
        peer_key = shared_pairs[dev_key]
        dev_obj = all_objects[dev_key]
        domain = dev_obj["domain"]
        if hattary_flags.get((domain, dev_obj["obj_id"], ATTR_SHARED_ENABLED)) != 1:
            raise ValueError(f"shared device {dev_key} missing 0x1B684==1")
        top = mdx_links.get((dev_key, 0x14142B), []) + mdx_links.get((dev_key, 0x1413F2), [])
        comp_list: list[tuple[int, int, int]] = []
        comp_proxy: list[tuple[int, int, int]] = []
        visited: set[tuple[int, int]] = set()
        for parent in top:
            for item_key in (parent, *mdx_links.get((parent, 0x1413F6), [])):
                if item_key in visited:
                    raise ValueError(f"duplicate shared submodule {item_key}")
                visited.add(item_key)
                o = all_objects[item_key]
                expected_unit = dev_key if item_key == parent else parent
                if (o["unit_type"], o["unit_id"]) != expected_unit:
                    raise ValueError(f"Unit mismatch on shared submodule {item_key}")
                # CPnSlaveBase::GetSharedDeviceSubmoduleList seeds byte with 1 before AUTGetByteAttribute.
                flag = hattary_flags.get((o["domain"], o["obj_id"], ATTR_SUBMOD_ASSIGNED), 1)
                comp_list.append((o["moduln"], o["submodn"], flag))
                if o["obj_type"] in (SHARED_PROXY_TYPE, SHARED_PROXY_SUB_TYPE):
                    comp_proxy.append((o["moduln"], -1 if item_key == parent else o["submodn"], 0))

        stored_list = saved_shared_memos.get((domain, dev_obj["obj_id"], ATTR_SHARED_LIST))
        stored_proxy = saved_shared_memos.get((domain, dev_obj["obj_id"], ATTR_SHARED_PROXY))
        list_status, list_warn = _classify_list_delta(comp_list, stored_list)
        proxy_status, proxy_warn = _classify_list_delta(comp_proxy, stored_proxy)
        dev_statuses: list[str] = []
        if domain.startswith("u7t"):
            dev_statuses.append("OUT_OF_SCOPE_STATION_OR_PROXY")
        for w in (list_warn, proxy_warn):
            if w:
                dev_statuses.append(w)
                warnings.append({"code": w, "device": [hex(dev_key[0]), dev_key[1]]})

        shared_devices_out.append({
            "obj_type": hex(dev_key[0]),
            "obj_id": dev_key[1],
            "domain": domain,
            "station_key": dev_station_map.get(dev_key),
            "peer": {"obj_type": hex(peer_key[0]), "obj_id": peer_key[1]},
            "list_1b60e": {
                "status": list_status,
                "computed_mdx": [list(t) for t in comp_list],
                "stored_dbt": [list(t) for t in stored_list] if stored_list is not None else None,
            },
            "proxy_1b70f": {
                "status": proxy_status,
                "computed_mdx": [list(t) for t in comp_proxy],
                "stored_dbt": [list(t) for t in stored_proxy] if stored_proxy is not None else None,
            },
            "statuses": dev_statuses,
        })

    return {
        "statuses": statuses,
        "warnings": warnings,
        "io_systems": list(systems_by_key.values()),
        "io_devices": io_devices_out,
        "cpnadr_summary": {
            "containers": cpn_counts["containers"],
            "entries": cpn_counts["entries"],
            "registered": cpn_counts["registered"],
            "distinct_registered_targets": len(distinct_reg_targets),
            "redirected_141830": cpn_counts["redirected_141830"],
            "valid_unregistered": cpn_counts["valid_unregistered"],
            "invalid": cpn_counts["invalid"],
            "iotype_64_nondiag": cpn_counts["iotype_64_nondiag"],
        },
        "shared_devices": shared_devices_out,
        "proxy_type_matches": proxy_matches,
    }
