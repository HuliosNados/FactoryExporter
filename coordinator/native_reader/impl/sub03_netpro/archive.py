"""Read-only MFC CArchive decoder for `S7Netze/S7NONFGX.tab` (SPEC-03-01..06, 08, 14).

Decodes schema `0x80000003` streams from byte 0 to exact physical EOF without
signature scanning, DLL execution, or COM. Enforces overlapping-window scalar
widths (`uint8` / `int16` / `int32`), five-slot `[min, max]` invariants without
clamping, reciprocal graph multiplicity, and Ethernet `0x145203` contracts.

Binary origin: `S7NONFGX.DLL` Win32 V56 (`145ed31ecaeb`) and `S7hcom_x.dll`
Win32 V56 (`477bca08314b`), documented in `research/NET_03_13/CLAIMS.tsv`.
"""

from __future__ import annotations

import re
import struct
from collections import Counter
from pathlib import Path
from typing import Any

NETPRO_SCHEMA_V3 = 0x80000003
ROOT_PREFIX = (1, 4)
KINDS = ("int", "byte", "str", "short", "a", "b", "time", "words", "extra")
ETHERNET_NODE_TYPE = 0x145203

_SCALAR_SPEC = {
    "byte": (1, False),
    "short": (2, True),
    "int": (4, True),
}

_TRANSPORT_BY_SUBNET = {0x145101: "MPI", 0x145102: "PROFIBUS", 0x145103: "ETHERNET"}
_TRANSPORT_BY_NODE = {0x145201: "MPI", 0x145202: "PROFIBUS", 0x145203: "ETHERNET"}
_PROFILE_LABEL = {1: "MPI", 2: "L2", 3: "H1"}
_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")


class NetProError(ValueError):
    """Structured K4 failure raised while decoding `S7NONFGX.tab`."""

    def __init__(self, code: str, detail: str) -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}")


class _ArchiveCursor:
    """Bounded little-endian cursor over `S7NONFGX.tab` bytes."""

    def __init__(self, data: bytes, pos: int = 0) -> None:
        self.data = data
        self.pos = pos

    def take(self, length: int) -> bytes:
        """Read `length` bytes or raise `CORRUPT_NETPRO_TRUNCATED_OR_EOF`."""
        if length < 0 or not (0 <= self.pos <= len(self.data) - length):
            raise NetProError(
                "CORRUPT_NETPRO_TRUNCATED_OR_EOF",
                f"underrun at {self.pos:#x}, need {length}",
            )
        chunk = self.data[self.pos : self.pos + length]
        self.pos += length
        return chunk

    def uint(self, width: int = 4) -> int:
        """Read unsigned little-endian integer of `width` bytes."""
        return int.from_bytes(self.take(width), "little")

    def count(self) -> int:
        """Decode 32-bit MFC `CArchive::ReadCount` (`u16` or `0xFFFF` + `u32`)."""
        n = self.uint(2)
        return self.uint(4) if n == 0xFFFF else n

    def string(self) -> str:
        """Decode narrow (`latin1`) or wide (`utf-16le`) MFC `CString`."""
        n = self.uint(1)
        width = 1
        if n == 0xFF:
            n = self.uint(2)
            if n == 0xFFFE:
                width = 2
                n = self.uint(1)
                if n == 0xFF:
                    n = self.uint(2)
            if n == 0xFFFF:
                n = self.uint(4)
                if n == 0xFFFFFFFF:
                    n = self.uint(8)
        raw = self.take(n * width)
        return raw.decode("latin1" if width == 1 else "utf-16le")


def unpack_scalar_window(payload: bytes, kind: str) -> tuple[list[int], int, list[str]]:
    """Decode 20-byte overlapping scalar payload into 5 typed slots (`SPEC-03-05`).

    Returns `(slots, raw_first_dword, warnings)`:
      - `byte`: 5x `uint8` (`0..255`), stride 1, adjacent 3B overlap must match
      - `short`: 5x `int16` (`-32768..32767`), stride 2, adjacent 2B overlap must match
      - `int`: 5x `int32` (`-2147483648..2147483647`), stride 4
      - Enforces `min <= max` and `min <= slot[2] <= max`.
      - Never clamps `slot[0]` or `slot[1]`; emits `SCALAR_VALUE_OUT_OF_DECLARED_BOUNDS`.
    """
    if kind not in _SCALAR_SPEC or len(payload) != 20:
        raise NetProError("CORRUPT_NETPRO_OVERLAP_OR_RANGE", f"kind={kind} len={len(payload)}")
    stride, signed = _SCALAR_SPEC[kind]
    windows = [payload[i : i + 4] for i in range(0, 20, 4)]
    if stride != 4:
        for first, second in zip(windows, windows[1:]):
            if first[stride:] != second[:-stride]:
                raise NetProError(
                    "CORRUPT_NETPRO_OVERLAP_OR_RANGE",
                    f"{kind} overlapping DWORD window mismatch",
                )
    raw_first = int.from_bytes(windows[0], "little")
    if not signed:
        slots = [w[0] for w in windows]
    else:
        fmt = "<h" if stride == 2 else "<i"
        slots = [struct.unpack_from(fmt, w, 0)[0] for w in windows]

    s0, s1, s2, mn, mx = slots
    if mn > mx:
        raise NetProError("CORRUPT_NETPRO_OVERLAP_OR_RANGE", f"{kind} min={mn} > max={mx}")
    if not (mn <= s2 <= mx):
        raise NetProError(
            "CORRUPT_NETPRO_OVERLAP_OR_RANGE",
            f"{kind} default slot[2]={s2} outside [{mn}, {mx}]",
        )
    warnings: list[str] = []
    if not (mn <= s0 <= mx) or not (mn <= s1 <= mx):
        warnings.append("SCALAR_VALUE_OUT_OF_DECLARED_BOUNDS")
    return slots, raw_first, warnings


def _hex_ip_to_dotted(token: str) -> str | None:
    """Format an 8-hex-digit IPv4 string as dotted decimal when valid."""
    if len(token) != 8 or not _HEX_RE.match(token):
        return None
    raw = bytes.fromhex(token)
    return ".".join(str(b) for b in raw)


class _NetProGraphDecoder:
    """Single-archive MFC object graph decoder for `S7NONFGX.tab`."""

    def __init__(self, data: bytes) -> None:
        self.ar = _ArchiveCursor(data)
        self.classes: dict[int, tuple[str, int]] = {}
        self.objects: dict[int, dict[str, Any]] = {}
        self.serial = 0
        self.warnings: list[dict[str, Any]] = []

    def _read_collections(self, *, extended: bool, owner_ctx: str) -> tuple[dict[str, int], dict[tuple[str, int], dict[str, Any]]]:
        """Decode 9 (schema 3) or 8 (schema 1) attribute collections (`SPEC-03-04..05`)."""
        counts: dict[str, int] = {}
        attrs: dict[tuple[str, int], dict[str, Any]] = {}
        seq = KINDS if extended else KINDS[:-1]
        for kind in seq:
            size = self.ar.count()
            counts[kind] = size
            if kind == "extra" and size != 0:
                raise NetProError("UNSUPPORTED_NETPRO_SCHEMA", f"nonzero extra collection count={size}")
            fixed_width = {"a": 16, "b": 16, "words": 4, "extra": 20}.get(kind)
            if fixed_width is not None:
                self.ar.take(size * fixed_width)
                continue
            for _ in range(size):
                key = self.ar.uint(4)
                key_dup = self.ar.uint(4)
                if key != key_dup or (kind, key) in attrs:
                    raise NetProError(
                        "CORRUPT_NETPRO_OVERLAP_OR_RANGE",
                        f"bad attribute key ({kind}, {key:#x} vs {key_dup:#x}) at {self.ar.pos:#x}",
                    )
                attr_name = self.ar.string()
                header = struct.unpack("<5H", self.ar.take(10))
                if kind in _SCALAR_SPEC:
                    if header[3] != 1:
                        raise NetProError(
                            "CORRUPT_NETPRO_OVERLAP_OR_RANGE",
                            f"scalar {kind} {key:#x} expected header[3]==1, got {header[3]}",
                        )
                    slots, raw_first, warns = unpack_scalar_window(self.ar.take(20), kind)
                    for w in warns:
                        self.warnings.append({
                            "code": w,
                            "owner": owner_ctx,
                            "kind": kind,
                            "attr_id": hex(key),
                            "slots": slots,
                        })
                    value: Any = slots[0]
                elif kind == "str":
                    if header[3] != 0:
                        raise NetProError(
                            "CORRUPT_NETPRO_OVERLAP_OR_RANGE",
                            f"str {key:#x} expected header[3]==0, got {header[3]}",
                        )
                    slots = [self.ar.string() for _ in range(5)]
                    raw_first = None
                    value = slots[0]
                else:
                    # kind == "time": 5x 32-bit CTime values.
                    if header[3] != 0:
                        raise NetProError(
                            "CORRUPT_NETPRO_OVERLAP_OR_RANGE",
                            f"time {key:#x} expected header[3]==0, got {header[3]}",
                        )
                    slots = list(struct.unpack("<5I", self.ar.take(20)))
                    raw_first = slots[0]
                    value = slots[0]
                suffix = self.ar.uint(4)
                fmt = self.ar.string()
                attrs[kind, key] = {
                    "name": attr_name,
                    "value": value,
                    "slots": slots,
                    "raw_first": raw_first,
                    "header": list(header),
                    "suffix": suffix,
                    "format": fmt,
                }
        return counts, attrs

    def _read_reference(self, depth: int = 0) -> int:
        """Decode an MFC class/object tag (`SPEC-03-03`)."""
        if depth >= 100:
            raise NetProError("CORRUPT_NETPRO_TAG_OR_CLASS", "recursion depth >= 100")
        start = self.ar.pos
        tag = self.ar.uint(2)
        if tag == 0xFFFF:
            schema = self.ar.uint(2)
            name_len = self.ar.uint(2)
            try:
                kind = self.ar.take(name_len).decode("ascii")
            except UnicodeDecodeError as exc:
                raise NetProError("CORRUPT_NETPRO_TAG_OR_CLASS", f"non-ASCII class name: {exc}") from exc
            if not kind:
                raise NetProError("CORRUPT_NETPRO_TAG_OR_CLASS", "empty class name")
            self.serial += 1
            self.classes[self.serial] = (kind, schema)
        elif tag & 0x8000:
            cls_idx = tag & 0x7FFF
            if cls_idx not in self.classes:
                raise NetProError("CORRUPT_NETPRO_TAG_OR_CLASS", f"unknown class index {cls_idx} at {start:#x}")
            kind, schema = self.classes[cls_idx]
        else:
            if tag != 0 and tag not in self.objects:
                raise NetProError("CORRUPT_NETPRO_TAG_OR_CLASS", f"unknown object index {tag} at {start:#x}")
            return tag

        self.serial += 1
        obj_idx = self.serial
        node: dict[str, Any] = {
            "archive_index": obj_idx,
            "kind": kind,
            "schema": schema,
            "start": start,
            "body": self.ar.pos,
            "links": {},
        }
        # Register before decoding body so cyclic back-references resolve cleanly.
        self.objects[obj_idx] = node
        self._read_body(node, depth)
        node["end"] = self.ar.pos
        return obj_idx

    def _read_relation(self, node: dict[str, Any], field: int, depth: int, mode: str = "one") -> None:
        """Decode `B1D75` relation header `(1, offset)` and target references."""
        owner = self.ar.uint(2)
        offset = self.ar.uint(4)
        if owner != 1 or offset != field:
            code = "UNSUPPORTED_NETPRO_SCHEMA" if node["kind"] == "root" else "CORRUPT_NETPRO_TAG_OR_CLASS"
            raise NetProError(code, f"{node['kind']} expected (1, {field:#x}), got ({owner}, {offset:#x})")
        size = self.ar.uint(4) if mode in ("many", "list") else 1
        if size > len(self.ar.data) // 2:
            raise NetProError("CORRUPT_NETPRO_TRUNCATED_OR_EOF", f"excessive relation count {size}")
        targets: list[tuple[int, int | None]] = []
        for _ in range(size):
            ref = self._read_reference(depth + 1)
            inv = None if mode in ("plain", "list") else self.ar.uint(4)
            targets.append((ref, inv))
        node["links"][field] = (owner, targets)

    def _read_body(self, node: dict[str, Any], depth: int) -> None:
        """Decode class-specific body fields (`NodeV0`, `SubnetV0`, stations, profiles)."""
        kind = node["kind"]
        net = kind in ("NodeV0", "SubnetV0")
        expected_schema = 3 if net else 1
        if node["schema"] != expected_schema:
            raise NetProError("UNSUPPORTED_NETPRO_SCHEMA", f"{kind} schema={node['schema']} != {expected_schema}")

        if net or kind in ("S7_300Station", "S7_400Station", "PGStation"):
            tod = struct.unpack("<7I", self.ar.take(28))
            node["tod"] = tod
            if net:
                node["ext48_hex"] = self.ar.take(48).hex()
            ctx = f"{kind}({tod[0]:#x},{tod[1]})"
            node["counts"], node["attrs"] = self._read_collections(extended=net, owner_ctx=ctx)
            node["link_start"] = self.ar.pos
            if kind == "NodeV0":
                self._read_relation(node, 0x164, depth)
                self._read_relation(node, 0x150, depth)
                self._read_relation(node, 0x178, depth, "plain")
                node["label"] = self.ar.string()
            elif kind == "SubnetV0":
                self._read_relation(node, 0x15C, depth, "many")
                self._read_relation(node, 0x194, depth, "plain")
                node["tail"] = [self.ar.uint(4), self.ar.string(), self.ar.uint(4)]
            else:
                self._read_relation(node, 0x150, depth, "many")
                str_count = 3 if kind == "PGStation" else 2
                node["strings"] = [self.ar.string() for _ in range(str_count)]
        elif kind in ("L2Profile", "MPIProfile"):
            self._read_relation(node, 0x68, depth, "plain")
        elif kind == "CAddressList":
            raw_bytes = self.ar.take(self.ar.count())
            maps = []
            for _ in range(2):
                cnt = self.ar.count()
                payload = self.ar.take(cnt * 5)
                entries = [
                    {"dword": struct.unpack_from("<I", payload, i * 5)[0], "byte": payload[i * 5 + 4]}
                    for i in range(cnt)
                ]
                maps.append(entries)
            node["bytes_len"] = len(raw_bytes)
            node["maps"] = maps
        elif kind not in ("H1NodeProfile", "L2NodeProfile", "MPINodeProfile", "H1Profile"):
            raise NetProError("CORRUPT_NETPRO_TAG_OR_CLASS", f"unsupported NetPro class {kind!r}")

    def decode(self) -> tuple[list[list[int]], dict[int, dict[str, Any]], list[dict[str, Any]]]:
        """Decode full stream from offset 0 to physical EOF and verify reciprocal edges."""
        if len(self.ar.data) < 14:
            raise NetProError("CORRUPT_NETPRO_TRUNCATED_OR_EOF", f"file len={len(self.ar.data)} < 14")
        sig = self.ar.uint(4)
        if sig != NETPRO_SCHEMA_V3:
            raise NetProError("UNSUPPORTED_NETPRO_SCHEMA", f"signature {sig:#x} != 0x80000003")

        roots: list[list[int]] = []
        for _ in range(3):
            block: dict[str, Any] = {"kind": "root", "links": {}}
            self._read_relation(block, 4, 0, "list")
            roots.append([ref for ref, _ in block["links"][4][1]])

        if self.ar.pos != len(self.ar.data):
            raise NetProError(
                "CORRUPT_NETPRO_TRUNCATED_OR_EOF",
                f"trailing bytes: pos={self.ar.pos} != len={len(self.ar.data)}",
            )
        self._validate_graph(roots)
        return roots, self.objects, self.warnings

    def _validate_graph(self, roots: list[list[int]]) -> None:
        """Verify root coverage, unique `(ObjType, ObjID)`, profiles, and reciprocal links."""
        expected_kinds = (
            {"SubnetV0"},
            {"NodeV0"},
            {"S7_300Station", "S7_400Station", "PGStation"},
        )
        for group, kinds in zip(roots, expected_kinds, strict=True):
            actual = [i for i, o in self.objects.items() if o["kind"] in kinds]
            if Counter(group) != Counter(actual):
                raise NetProError("CORRUPT_NETPRO_RECIPROCAL_LINK", f"root mismatch for {kinds}")
            keys = [self.objects[i]["tod"][:2] for i in group]
            if len(set(keys)) != len(keys):
                raise NetProError("CORRUPT_NETPRO_TAG_OR_CLASS", f"duplicate (ObjType, ObjID) in {kinds}")

        def check_profile(idx: int, field: int, expected_kind: str) -> int:
            target = self.objects[idx]["links"][field][1][0][0]
            if not target or self.objects[target]["kind"] != expected_kind:
                raise NetProError("CORRUPT_NETPRO_TAG_OR_CLASS", f"bad profile {expected_kind} on {idx}")
            return target

        for idx in roots[0] + roots[1]:
            item = self.objects[idx]
            typ = item["tod"][0]
            is_subnet = item["kind"] == "SubnetV0"
            family = typ - (0x145100 if is_subnet else 0x145200)
            if family not in (1, 2, 3):
                raise NetProError("UNSUPPORTED_NETPRO_SCHEMA", f"unsupported transport type {typ:#x}")
            prefix = _PROFILE_LABEL[family]
            if is_subnet:
                p_idx = check_profile(idx, 0x194, prefix + "Profile")
                if family != 3:
                    check_profile(p_idx, 0x68, "CAddressList")
            else:
                check_profile(idx, 0x178, prefix + "NodeProfile")

        for parent_group, fwd_field, rev_field in ((roots[0], 0x164, 0x15C), (roots[2], 0x150, 0x150)):
            forward: Counter[tuple[int, int]] = Counter()
            for node_idx in roots[1]:
                node = self.objects[node_idx]
                target, inv = node["links"][fwd_field][1][0]
                if not target:
                    if fwd_field != 0x164 or inv != 0:
                        raise NetProError("CORRUPT_NETPRO_RECIPROCAL_LINK", f"null link {fwd_field:#x} inv={inv}")
                    continue
                if target not in parent_group or inv != rev_field:
                    raise NetProError("CORRUPT_NETPRO_RECIPROCAL_LINK", f"bad target/inverse on node {node_idx}")
                if fwd_field == 0x164 and self.objects[target]["tod"][0] + 0x100 != node["tod"][0]:
                    raise NetProError("CORRUPT_NETPRO_RECIPROCAL_LINK", "subnet/node transport mismatch")
                forward[target, node_idx] += 1
            backward = Counter(
                (p_idx, child_idx)
                for p_idx in parent_group
                for child_idx, _ in self.objects[p_idx]["links"][rev_field][1]
            )
            if forward != backward:
                raise NetProError("CORRUPT_NETPRO_RECIPROCAL_LINK", f"asymmetric links on {fwd_field:#x}")


def _extract_ethernet_fields(
    node: dict[str, Any],
    subnet_archive_idx: int,
    warnings: list[dict[str, Any]],
) -> dict[str, Any]:
    """Validate and project Ethernet (`0x145203`) attributes (`SPEC-03-08`)."""
    attrs = node["attrs"]
    try:
        fa2 = attrs["str", 0xFA2]["slots"][0]
        fe0 = attrs["str", 0xFE0]["slots"][0]
        fe1_entry = attrs["str", 0xFE1]
        fe2_slots = attrs["str", 0xFE2]["slots"]
        fe3_slots = attrs["str", 0xFE3]["slots"]
        fe5 = attrs["str", 0xFE5]["slots"][0]
        fdf = attrs["byte", 0xFDF]["value"]
        fe8 = attrs["byte", 0xFE8]["value"]
        fea = attrs["byte", 0xFEA]["value"]
    except KeyError as exc:
        raise NetProError("CORRUPT_NETPRO_OVERLAP_OR_RANGE", f"missing Ethernet attr {exc}") from exc

    if fe1_entry["header"][-1] != 1 or fe1_entry["suffix"] != 0xFE3 or fe1_entry["format"] != "%s":
        raise NetProError("CORRUPT_NETPRO_OVERLAP_OR_RANGE", "invalid FE1->FE3 descriptor")
    if len(fa2) != 12 or not _HEX_RE.match(fa2):
        raise NetProError("CORRUPT_NETPRO_OVERLAP_OR_RANGE", f"invalid MAC 0xFA2 len={len(fa2)}")
    for label, val in (("0xFE0", fe0), ("0xFE1", fe1_entry["slots"][0]), ("0xFE2", fe2_slots[0]), ("0xFE5", fe5)):
        if len(val) != 8 or not _HEX_RE.match(val):
            raise NetProError("CORRUPT_NETPRO_OVERLAP_OR_RANGE", f"invalid {label} len={len(val)}")

    fe3 = fe3_slots[0]
    if not _HEX_RE.match(fe3):
        raise NetProError("CORRUPT_NETPRO_OVERLAP_OR_RANGE", "non-hex 0xFE3")
    node_statuses: list[str] = []
    if fe2_slots[0] != fe3 or len(fe3) != 8:
        if (
            subnet_archive_idx == 0
            and fe8 == 0
            and all(len(s) == 8 for s in fe2_slots[:3])
            and all(len(s) == 7 for s in fe3_slots[:3])
        ):
            node_statuses.append("ANOMALOUS_SHORT_FE3_UNLINKED")
            warnings.append({
                "code": "ANOMALOUS_SHORT_FE3_UNLINKED",
                "node_id": node["tod"][1],
                "fe2_len": len(fe2_slots[0]),
                "fe3_len": len(fe3),
            })
        else:
            raise NetProError(
                "CORRUPT_NETPRO_OVERLAP_OR_RANGE",
                f"unexpected FE2/FE3 mismatch on node {node['tod'][1]}",
            )

    # RouterAddress strictly reads 0xFE2 per S7hcom_x!0x1001E8A5 (never 0xFE3).
    return {
        "mac_hex": fa2,
        "ip_hex": fe0,
        "ip_dotted": _hex_ip_to_dotted(fe0),
        "subnet_mask_hex": fe5,
        "subnet_mask_dotted": _hex_ip_to_dotted(fe5),
        "router_active": int(fe8 != 0),
        "router_active_raw": fe8,
        "router_address_source": "0xfe2",
        "router_address_hex": fe2_slots[0],
        "router_address_dotted": _hex_ip_to_dotted(fe2_slots[0]),
        "fe1_hex": fe1_entry["slots"][0],
        "fe3_shadow_hex": fe3,
        "fe2_equals_fe3": fe2_slots[0] == fe3,
        "fdf_pg_ip_active_byte": fdf,
        "fea_ip_active_byte": fea,
        "statuses": node_statuses,
    }


def _format_attributes(attrs: dict[tuple[str, int], dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Serialize `(kind, key)` attribute map into deterministic JSON keys."""
    out: dict[str, dict[str, Any]] = {}
    for (kind, key), entry in sorted(attrs.items(), key=lambda item: (item[0][0], item[0][1])):
        out[f"{kind}:{key:#x}"] = entry
    return out


def read_netpro(project_dir: Path | str) -> dict[str, Any]:
    """Read `S7Netze/S7NONFGX.tab` under `project_dir` into a normalized dictionary.

    Isolates missing or malformed archives with explicit `statuses` codes from
    `FAILURE_CODES.tsv` without crashing the caller.
    """
    project = Path(project_dir).resolve()
    result: dict[str, Any] = {
        "schema": hex(NETPRO_SCHEMA_V3),
        "statuses": [],
        "warnings": [],
        "object_count": 0,
        "attribute_counts": {},
        "subnets": [],
        "nodes": [],
        "archived_stations": [],
    }
    try:
        netze_dir = (project / "S7Netze").resolve()
        tab_path = (netze_dir / "S7NONFGX.tab").resolve()
        if netze_dir.parent != project or tab_path.parent != netze_dir:
            raise NetProError("CORRUPT_NETPRO_TAG_OR_CLASS", "external S7Netze path rejected")
        if not tab_path.is_file():
            result["statuses"].append("MISSING_NETPRO_TAB")
            return result
        raw = tab_path.read_bytes()
        decoder = _NetProGraphDecoder(raw)
        roots, objects, warnings = decoder.decode()
    except NetProError as exc:
        result["statuses"].append(exc.code)
        result["error_detail"] = exc.detail
        return result
    except OSError as exc:
        result["statuses"].append("CORRUPT_NETPRO_TRUNCATED_OR_EOF")
        result["error_detail"] = str(exc)
        return result

    attr_totals: Counter[str] = Counter()
    for obj in objects.values():
        for (kind, _) in obj.get("attrs", ()):
            attr_totals[kind] += 1

    subnet_by_archive: dict[int, tuple[int, int]] = {
        idx: objects[idx]["tod"][:2] for idx in roots[0]
    }
    station_by_archive: dict[int, tuple[int, int, str]] = {
        idx: (objects[idx]["tod"][0], objects[idx]["tod"][1], objects[idx]["kind"])
        for idx in roots[2]
    }

    subnets_out: list[dict[str, Any]] = []
    for idx in roots[0]:
        sub = objects[idx]
        tod = sub["tod"]
        name_entry = sub["attrs"].get(("str", 0x1001))
        net_id_entry = sub["attrs"].get(("str", 0xA00D))
        subnets_out.append({
            "obj_type": hex(tod[0]),
            "obj_id": tod[1],
            "transport": _TRANSPORT_BY_SUBNET[tod[0]],
            "name": name_entry["value"] if name_entry else sub["tail"][1],
            "net_id_hex": net_id_entry["value"] if net_id_entry else "",
            "env_type": hex(tod[4]),
            "env_id": tod[5],
            "node_keys": [
                {"obj_type": hex(objects[n_idx]["tod"][0]), "obj_id": objects[n_idx]["tod"][1]}
                for n_idx, _ in sub["links"][0x15C][1]
            ],
            "attributes": _format_attributes(sub["attrs"]),
        })

    nodes_out: list[dict[str, Any]] = []
    for idx in roots[1]:
        node = objects[idx]
        tod = node["tod"]
        sub_idx = node["links"][0x164][1][0][0]
        st_idx = node["links"][0x150][1][0][0]
        sub_key = subnet_by_archive.get(sub_idx)
        st_info = station_by_archive[st_idx]
        entry: dict[str, Any] = {
            "obj_type": hex(tod[0]),
            "obj_id": tod[1],
            "transport": _TRANSPORT_BY_NODE[tod[0]],
            "label": node["label"],
            "env_type": hex(tod[4]),
            "env_id": tod[5],
            "subnet": (
                {"obj_type": hex(sub_key[0]), "obj_id": sub_key[1]}
                if sub_key is not None
                else None
            ),
            "station": {
                "obj_type": hex(st_info[0]),
                "obj_id": st_info[1],
                "class_name": st_info[2],
            },
            "attributes": _format_attributes(node["attrs"]),
        }
        if tod[0] == ETHERNET_NODE_TYPE:
            entry["ethernet"] = _extract_ethernet_fields(node, sub_idx, warnings)
        elif ("byte", 0x836) in node["attrs"]:
            entry["bus_address"] = node["attrs"][("byte", 0x836)]["value"]
        nodes_out.append(entry)

    stations_out: list[dict[str, Any]] = []
    for idx in roots[2]:
        st = objects[idx]
        tod = st["tod"]
        stations_out.append({
            "obj_type": hex(tod[0]),
            "obj_id": tod[1],
            "class_name": st["kind"],
            "strings": st["strings"],
            "env_type": hex(tod[4]),
            "env_id": tod[5],
            "node_keys": [
                {"obj_type": hex(objects[n_idx]["tod"][0]), "obj_id": objects[n_idx]["tod"][1]}
                for n_idx, _ in st["links"][0x150][1]
            ],
            "attributes": _format_attributes(st["attrs"]),
        })

    result.update(
        warnings=warnings,
        object_count=len(objects),
        attribute_counts=dict(sorted(attr_totals.items())),
        subnets=subnets_out,
        nodes=nodes_out,
        archived_stations=stations_out,
    )
    return result
