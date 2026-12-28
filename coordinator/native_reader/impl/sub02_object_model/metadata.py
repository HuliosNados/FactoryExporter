"""Read-only metadata catalog combining `366_S7ser.dat` and `s7hMetaData*.umf`.

Implements SPEC-02-02 and SPEC-02-03 (K2C1-05..K2C1-18, OBJ_K3_04, OBJ_K3_05):
  - `S7SerCache`: parses MFC CArchive `"AUTAPI Serialize Version 1.3"` to EOF.
  - `UmfMetadataStore`: replicates `S7HTOOLX` section/key/basetype/subtype/
    reciprocal-relation finalization (`FIRST WINS` attrs, `LAST WINS` positive
    `ObjType`), `GetTypeAttribute` recursive DFS (`K2C1-09`), and `S7HPrxyX`
    accept gate `0x10017002`.
  - `MetadataCatalog`: merges both layers with proven precedence **`SER > UMF`**.
    Exposes `ser_overrides_umf=False` solely for mutation testing.

Pure Python standard library; zero imports from `research/`.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .models import OUT_OF_SCOPE_SPECIAL_TYPES, RES_OFFLINE_TYPE, RES_PLC_TYPE


# S7HPrxyX!0x10017002 AcceptDerivedSet base types (K2C1-13).
_GATE_BASE_A3 = 0x1410A3
_GATE_BASE_A2 = 0x1410A2
_GATE_BASE_9D = 0x14109D
_GATE_EXCL_A8 = 0x1410A8
_GATE_BASE_A9 = 0x1410A9


@dataclass
class SerRelation:
    """Relation descriptor stored in `366_S7ser.dat`."""

    owner_type: int
    rel_id: int
    inverse_rel_id: int
    aux: int
    deep: int
    flag1: int


@dataclass
class SerObjType:
    """`CObjType` entry deserialized from `366_S7ser.dat`."""

    name: str
    dll: str
    prefix: str
    obj_type: int
    subtypes: list[int] = field(default_factory=list)
    basetypes: list[int] = field(default_factory=list)
    props: dict[str, str] = field(default_factory=dict)
    rel_owners: dict[int, int] = field(default_factory=dict)


@dataclass
class UmfRelation:
    """Parsed ASCII `relation=` record from `s7hMetaData*.umf`."""

    rel_id: int
    inv_rel_id: int
    deep: int
    aux: int
    target_name: str
    is_reciprocal: bool = False


@dataclass
class UmfTypeEntry:
    """Single type section inside `UmfMetadataStore`."""

    name: str
    obj_type: int
    attrs: dict[str, str] = field(default_factory=dict)
    basetype_names: list[str] = field(default_factory=list)
    subtype_names: list[str] = field(default_factory=list)
    bases: list[UmfTypeEntry] = field(default_factory=list)
    relations: list[UmfRelation] = field(default_factory=list)


def _parse_c_int_base0(raw: str) -> int:
    """Emulate C `strtol(..., 0)` for hex/octal/decimal metadata literals."""
    match = re.match(r"^\s*([+-]?(?:0[xX][0-9a-fA-F]+|0[0-7]*|[1-9][0-9]*))", raw)
    if not match:
        return 0
    token = match.group(1)
    try:
        if token.lower().startswith(("0x", "+0x", "-0x")):
            return int(token, 16)
        if re.match(r"^[+-]?0[0-7]+$", token):
            return int(token, 8)
        return int(token, 10)
    except ValueError:
        return 0


def _parse_ascii_relation(val: str) -> UmfRelation:
    """Emulate `S7HTOOLX!0x10012AF5` ASCII relation parsing."""
    rel_id = _parse_c_int_base0(val)
    comma_idx = val.find(",")
    after_comma = val[comma_idx + 1 :] if comma_idx != -1 else val[1:]
    mt = re.match(r"([A-Za-z0-9_]+)", after_comma)
    target_name = mt.group(1) if mt else ""

    aux = 0
    brace_idx = val.find("{")
    if brace_idx != -1:
        aux = _parse_c_int_base0(val[brace_idx + 1 :])

    inv_rel_id = 0
    brack_idx = val.find("[")
    if brack_idx != -1:
        inv_rel_id = _parse_c_int_base0(val[brack_idx + 1 :])

    semi_idx = val.find(";")
    deep = 1 if (semi_idx != -1 and "deep" in val[semi_idx:]) else 0
    return UmfRelation(
        rel_id=rel_id, inv_rel_id=inv_rel_id, deep=deep, aux=aux, target_name=target_name
    )


class S7SerCache:
    """Read-only parser for frozen `366_S7ser.dat` (`AUTAPI Serialize Version 1.3`)."""

    def __init__(self, ser_path: Path | None = None) -> None:
        self.by_type: dict[int, SerObjType] = {}
        self.by_name: dict[str, SerObjType] = {}
        self.relations: dict[tuple[int, int], SerRelation] = {}
        self.override_count = 0
        if ser_path is not None:
            self._load(ser_path.read_bytes())

    def _load(self, data: bytes) -> None:
        pos = 0
        size = len(data)
        refs: list[tuple[str, Any] | None] = [None]

        def take(n: int) -> bytes:
            nonlocal pos
            if n < 0 or pos + n > size:
                raise ValueError(f"366_S7ser EOF at {pos:#x} (need {n})")
            chunk = data[pos : pos + n]
            pos += n
            return chunk

        def u(n: int = 4) -> int:
            return int.from_bytes(take(n), "little")

        def read_count() -> int:
            c = u(2)
            return u(4) if c == 0xFFFF else c

        def read_cstring() -> str:
            n = u(1)
            width = 1
            if n == 0xFF:
                n = u(2)
                if n == 0xFFFE:
                    width = 2
                    n = u(1)
                    if n == 0xFF:
                        n = u(2)
                if n == 0xFFFF:
                    n = u(4)
                    if n == 0xFFFFFFFF:
                        n = u(8)
            return take(n * width).decode("utf-16le" if width == 2 else "latin-1")

        def read_pairs(fn: Any) -> list[Any]:
            return [fn() for _ in range(read_count())]

        def read_obj() -> SerObjType:
            tag = u(2)
            if tag == 0xFFFF:
                schema = u(2)
                cname = take(u(2)).decode("ascii")
                if (schema, cname) != (1, "CObjType"):
                    raise ValueError(f"Unexpected CArchive class: {(schema, cname)}")
                refs.append(("class", cname))
            else:
                if tag == 0x7FFF:
                    tag = u(4)
                    classbit = 0x80000000
                else:
                    classbit = 0x8000
                entry = refs[tag & (classbit - 1)]
                assert entry is not None
                kind, val = entry
                if not (tag & classbit):
                    assert kind == "object"
                    return val
                assert kind == "class" and val == "CObjType"

            ref_idx = len(refs)
            refs.append(("object", None))
            _flag = u(1)
            name = read_cstring()
            dll = read_cstring()
            prefix = read_cstring()
            obj_type = u(4)
            m1_sub = read_pairs(lambda: (u(4), u(4)))
            m2_base = read_pairs(lambda: (u(4), u(4)))
            m3_props = read_pairs(lambda: (read_cstring(), read_cstring()))
            m4_owners = read_pairs(lambda: (u(4), u(4)))
            overrides = read_pairs(lambda: (u(4), read_cstring(), read_cstring()))
            self.override_count += len(overrides)

            item = SerObjType(
                name=name,
                dll=dll,
                prefix=prefix,
                obj_type=obj_type,
                subtypes=[v for _, v in m1_sub],
                basetypes=[v for _, v in m2_base],
                props={k: v for k, v in m3_props},
                rel_owners={k: v for k, v in m4_owners},
            )
            refs[ref_idx] = ("object", item)
            return item

        header = read_cstring()
        if header != "AUTAPI Serialize Version 1.3":
            raise ValueError(f"Unsupported S7ser header: {header!r}")

        for _ in range(read_count()):
            _key = read_cstring()
            obj = read_obj()
            self.by_type[obj.obj_type] = obj
            self.by_name[obj.name] = obj

        for _ in range(read_count()):
            k_owner, k_rel = u(4), u(4)
            v0, v1, v2, v3 = u(4), u(4), u(4), u(4)
            f0, f1 = u(1), u(1)
            _targets = read_pairs(lambda: (u(4), u(4)))
            self.relations[(k_owner, k_rel)] = SerRelation(
                owner_type=v0, rel_id=v1, inverse_rel_id=v2, aux=v3, deep=f0, flag1=f1
            )

        if pos != size:
            raise ValueError(f"366_S7ser trailing unconsumed bytes: {size - pos}")

    def get_attribute(
        self, obj_type: int, attr_name: str, visited: set[int] | None = None
    ) -> str | None:
        """Recursively resolve an attribute via DFS over `basetypes`."""
        if visited is None:
            visited = set()
        if obj_type in visited:
            return None
        visited.add(obj_type)
        rec = self.by_type.get(obj_type)
        if rec is None:
            return None
        if attr_name in rec.props:
            return rec.props[attr_name]
        for base_id in rec.basetypes:
            val = self.get_attribute(base_id, attr_name, visited)
            if val is not None:
                return val
        return None

    def is_derived(self, obj_type: int, base_type: int, visited: set[int] | None = None) -> bool:
        """Return True if `obj_type` inherits from `base_type`."""
        if visited is None:
            visited = set()
        if obj_type in visited:
            return False
        visited.add(obj_type)
        rec = self.by_type.get(obj_type)
        if rec is None:
            return False
        for b in rec.basetypes:
            if b == base_type or self.is_derived(b, base_type, visited):
                return True
        return False

    def is_deep(self, obj_type: int, rel_id: int) -> int:
        rec = self.by_type.get(obj_type)
        if rec is None:
            return 0
        owner = rec.rel_owners.get(rel_id)
        if owner is None:
            return 0
        desc = self.relations.get((owner, rel_id))
        return 1 if (desc is not None and desc.deep != 0) else 0

    def get_inverse(self, obj_type: int, rel_id: int) -> int:
        rec = self.by_type.get(obj_type)
        if rec is None:
            return -1
        owner = rec.rel_owners.get(rel_id)
        if owner is None:
            return 0
        desc = self.relations.get((owner, rel_id))
        return desc.inverse_rel_id if desc is not None else 0


class UmfMetadataStore:
    """Read-only `s7hMetaData*.umf` loader replicating `S7HTOOLX` semantics."""

    def __init__(self) -> None:
        self._neg_id = -1
        self._batch: dict[str, UmfTypeEntry] = {}
        self.by_type: dict[int, UmfTypeEntry] = {}
        self.by_name: dict[str, UmfTypeEntry] = {}
        self._current: UmfTypeEntry | None = None
        self._mode = 1

    def load_file(self, path: Path) -> None:
        """Load one uncompressed UMF metadata file (filter OFF)."""
        if not path.is_file():
            return
        self._mode = 1 if not self.by_type else 2
        self._current = None
        for raw_line in path.read_text(encoding="latin-1", errors="replace").splitlines():
            line = raw_line.rstrip("\r\n")
            if not line:
                continue
            if line.startswith("["):
                end_br = line.find("]")
                if end_br > 1:
                    self._select_section(line[1:end_br])
                continue
            eq = line.find("=")
            if eq != -1:
                self._apply_key(line[:eq], line[eq + 1 :])
        self._finalize_batch()

    def _select_section(self, name: str) -> None:
        if name in self._batch:
            self._current = self._batch[name]
            return
        if self._mode == 2 and name in self.by_name:
            self._current = None
            return
        entry = UmfTypeEntry(name=name, obj_type=self._neg_id)
        self._neg_id -= 1
        self._batch[name] = entry
        self._current = entry

    def _apply_key(self, key: str, val: str) -> None:
        if self._current is None:
            return
        low = key.lower()
        if low == "objtype":
            parsed = _parse_c_int_base0(val)
            signed = struct.unpack("<i", struct.pack("<I", parsed & 0xFFFFFFFF))[0]
            if signed > 0:
                self._current.obj_type = signed
        elif low == "basetype":
            self._current.basetype_names.append(val)
        elif low == "subtype":
            self._current.subtype_names.append(val)
        elif low == "relation":
            self._current.relations.append(_parse_ascii_relation(val))
        else:
            # std::map::insert semantics: FIRST WINS.
            self._current.attrs.setdefault(key, val)

    def _lookup(self, name: str) -> UmfTypeEntry | None:
        return self._batch.get(name) or self.by_name.get(name)

    def _finalize_batch(self) -> None:
        self._current = None
        for entry in (self._batch[k] for k in sorted(self._batch)):
            for bname in entry.basetype_names:
                base = self._lookup(bname)
                if base is not None:
                    entry.bases.append(base)
            for sname in entry.subtype_names:
                sub = self._lookup(sname)
                if sub is not None:
                    sub.bases.append(entry)
            entry.basetype_names.clear()
            entry.subtype_names.clear()
            if entry.obj_type < 0:
                entry.attrs.clear()
            for rel in list(entry.relations):
                tgt = self._lookup(rel.target_name)
                if tgt is None or rel.inv_rel_id <= 0:
                    continue
                if not any(r.rel_id == rel.inv_rel_id for r in tgt.relations):
                    tgt.relations.append(
                        UmfRelation(
                            rel_id=rel.inv_rel_id,
                            inv_rel_id=rel.rel_id,
                            deep=0,
                            aux=0,
                            target_name=entry.name,
                            is_reciprocal=True,
                        )
                    )
            if entry.obj_type not in self.by_type:
                self.by_type[entry.obj_type] = entry
                self.by_name.setdefault(entry.name, entry)
        self._batch.clear()

    def _is_derived_entry(
        self, entry: UmfTypeEntry, base_type: int, visited: set[int] | None = None
    ) -> bool:
        if visited is None:
            visited = set()
        eid = id(entry)
        if eid in visited:
            return False
        visited.add(eid)
        for base in entry.bases:
            if base.obj_type == base_type or self._is_derived_entry(base, base_type, visited):
                return True
        return False

    def is_derived(self, obj_type: int, base_type: int) -> bool:
        entry = self.by_type.get(obj_type)
        return self._is_derived_entry(entry, base_type) if entry is not None else False

    def passes_accept_gate(self, obj_type: int) -> bool:
        """Emulate `S7HPrxyX!0x10017002` AcceptDerivedSet gate (K2C1-13)."""
        return (
            self.is_derived(obj_type, _GATE_BASE_A3)
            or self.is_derived(obj_type, _GATE_BASE_A2)
            or (
                self.is_derived(obj_type, _GATE_BASE_9D)
                and not self.is_derived(obj_type, _GATE_EXCL_A8)
            )
            or self.is_derived(obj_type, _GATE_BASE_A9)
        )

    def _get_attr_dfs(
        self, entry: UmfTypeEntry, attr_name: str, visited: set[int] | None = None
    ) -> str | None:
        if visited is None:
            visited = set()
        eid = id(entry)
        if eid in visited:
            return None
        visited.add(eid)
        if attr_name in entry.attrs:
            return entry.attrs[attr_name]
        for base in entry.bases:
            val = self._get_attr_dfs(base, attr_name, visited)
            if val is not None:
                return val
        return None

    def get_attribute(self, obj_type: int, attr_name: str, *, recursive: bool = True) -> str | None:
        """Emulate `S7HTOOLX!GetTypeAttribute` (`recursive=True` -> DFS, K2C1-09)."""
        entry = self.by_type.get(obj_type)
        if entry is None:
            return None
        if not recursive:
            return entry.attrs.get(attr_name)
        return self._get_attr_dfs(entry, attr_name)

    def _find_relation_dfs(
        self, entry: UmfTypeEntry, rel_id: int, visited: set[int] | None = None
    ) -> UmfRelation | None:
        if visited is None:
            visited = set()
        eid = id(entry)
        if eid in visited:
            return None
        visited.add(eid)
        for rel in entry.relations:
            if rel.rel_id == rel_id:
                return rel
        for base in entry.bases:
            found = self._find_relation_dfs(base, rel_id, visited)
            if found is not None:
                return found
        return None

    def is_deep(self, obj_type: int, rel_id: int) -> int:
        entry = self.by_type.get(obj_type)
        if entry is None:
            return 0
        rel = self._find_relation_dfs(entry, rel_id)
        return 1 if (rel is not None and rel.deep != 0) else 0

    def get_inverse(self, obj_type: int, rel_id: int) -> int:
        entry = self.by_type.get(obj_type)
        if entry is None:
            return -1
        rel = self._find_relation_dfs(entry, rel_id)
        return rel.inv_rel_id if rel is not None else 0


class MetadataCatalog:
    """Merged `SER > UMF` metadata catalog for Subsystem 02 v1."""

    def __init__(
        self,
        meta_root: Path | None = None,
        ser_file: Path | None = None,
        *,
        ser_overrides_umf: bool = True,
    ) -> None:
        self.ser_overrides_umf = ser_overrides_umf
        self.ser = S7SerCache(ser_file) if ser_file is not None else S7SerCache(None)
        self.umf = UmfMetadataStore()
        if meta_root is not None:
            self.umf.load_file(meta_root / "s7hMetaData.umf")
            extra = meta_root / "s7hMetaDataAdd.umf"
            if extra.is_file():
                self.umf.load_file(extra)

    def get_type_attribute(
        self, obj_type: int, attr_name: str, *, recursive: bool = True
    ) -> str | None:
        """Resolve an attribute honoring `ser_overrides_umf` precedence (SPEC-02-02)."""
        order = ("SER", "UMF") if self.ser_overrides_umf else ("UMF", "SER")
        for layer in order:
            if layer == "SER":
                if obj_type in self.ser.by_type:
                    val = self.ser.get_attribute(obj_type, attr_name)
                    if val is not None:
                        return val
            else:
                val = self.umf.get_attribute(obj_type, attr_name, recursive=recursive)
                if val is not None:
                    return val
        return None

    def resolve_hw_domain(self, obj_type: int) -> str | None:
        """Resolve `hOmSave7/<domain>` via `HW_DB_V3` -> `server` prefix before '.'."""
        hw_db = self.get_type_attribute(obj_type, "HW_DB_V3")
        if hw_db:
            return hw_db.strip().split("\\")[0].strip().lower()
        srv = self.get_type_attribute(obj_type, "server")
        if srv:
            return srv.split(".", 1)[0].strip().lower()
        return None

    def classify_scope(self, obj_type: int, domain_name: str = "") -> str:
        """Classify an object type or domain against PROFILE_V1 exclusions."""
        dlow = domain_name.lower()
        if dlow.startswith(("u7t", "u7y")):
            return "OUT_OF_SCOPE_SIMOTION_STARTER"
        if dlow.startswith("wcf_"):
            return "OUT_OF_SCOPE_HMI"
        if obj_type in OUT_OF_SCOPE_SPECIAL_TYPES:
            return "OUT_OF_SCOPE_SPECIAL"
        if obj_type == RES_PLC_TYPE:
            return "OUT_OF_SCOPE_SPECIAL"
        if obj_type == RES_OFFLINE_TYPE:
            return "IN_SCOPE"
        if obj_type in self.ser.by_type or obj_type in self.umf.by_type:
            return "IN_SCOPE"
        return "UNRESOLVED"

    def lookup_relation_meta(self, obj_type: int, rel_id: int) -> tuple[int | None, int | None, str]:
        """Return `(deep, inverse_rel_id, source_layer)` matching OBJ_K3_04 K2 replay."""
        if self.ser_overrides_umf:
            if obj_type in self.ser.by_type:
                return (
                    self.ser.is_deep(obj_type, rel_id),
                    self.ser.get_inverse(obj_type, rel_id),
                    "SER",
                )
            if obj_type in self.umf.by_type and self.umf.passes_accept_gate(obj_type):
                return (
                    self.umf.is_deep(obj_type, rel_id),
                    self.umf.get_inverse(obj_type, rel_id),
                    "UMF",
                )
        else:
            if obj_type in self.umf.by_type and self.umf.passes_accept_gate(obj_type):
                return (
                    self.umf.is_deep(obj_type, rel_id),
                    self.umf.get_inverse(obj_type, rel_id),
                    "UMF",
                )
            if obj_type in self.ser.by_type:
                return (
                    self.ser.is_deep(obj_type, rel_id),
                    self.ser.get_inverse(obj_type, rel_id),
                    "SER",
                )
        return None, None, "unknown"

    def classify_relation_direction(
        self,
        src_type: int,
        rel_id: int,
        tgt_type: int,
    ) -> tuple[str, str]:
        """Classify an `HRELATI1` edge into `child`/`parent`/`friend`/`UNRESOLVED`."""
        deep, inverse, layer = self.lookup_relation_meta(src_type, rel_id)
        if deep is None:
            return "UNRESOLVED", layer
        if deep > 0:
            return "child", layer
        if inverse is None:
            return "UNRESOLVED", layer
        if inverse > 0:
            rev_deep, _rev_inv, _rev_layer = self.lookup_relation_meta(tgt_type, inverse)
            if rev_deep is None:
                return "UNRESOLVED", layer
            return ("parent" if rev_deep > 0 else "friend"), layer
        return "friend", layer
