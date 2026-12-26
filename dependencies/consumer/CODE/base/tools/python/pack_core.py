"""Offline I/O, provenance and identity primitives. Standard library only."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from pathlib import Path, PureWindowsPath
from typing import Any

VERSION = "machine-pack-v3.3"
SCHEMA_VERSION = 4


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def stable(kind: str, *parts: Any) -> str:
    # JSON prevents ambiguous delimiter concatenation. No lossy display-name slug.
    raw = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
    return kind + "_" + digest(raw.encode("utf-8"))[:24]


def text_auto(path: Path) -> tuple[str, str]:
    raw = path.read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16"), "utf-16"
    for enc in ("utf-8-sig", "cp1251", "cp1252"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            pass
    raise ValueError("SOURCE_ENCODING_UNRESOLVED: " + str(path))


def read_csv(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    text, _ = text_auto(path)
    return [{k: v or "" for k, v in row.items() if k is not None}
            for row in csv.DictReader(io.StringIO(text, newline=""))]


def write_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def write_json(path: Path, value: Any, *, ascii_only=False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=ascii_only, indent=2), encoding="utf-8")
    tmp.replace(path)


def load_json(path: Path, default=None):
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8-sig"))


def logical_path(value: str) -> str:
    return re.sub(r"[\\/]+", "/", (value or "").strip()).strip("/").casefold()


def under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def safe_child(root: Path, value: str) -> Path:
    p = root / value.replace("\\", "/")
    if not under(p, root):
        raise ValueError("PATH_OUTSIDE_ROOT: " + value)
    return p


def export_dir(row: dict, factory: Path, assets: Path) -> Path | None:
    """Use exact current checkpoint. Never select a generation by modification time."""
    value = row.get("LastExportPath", "").strip()
    p = Path(value)
    if value and p.is_dir() and under(p, assets):
        return p.resolve()
    # Relocated FactoryExport is accepted only at the exact recorded suffix.
    parts = value.replace("\\", "/").split("/")
    for i, part in enumerate(parts):
        if part.casefold() == "assets":
            candidate = safe_child(assets, "/".join(parts[i + 1:]))
            if candidate.is_dir():
                return candidate
    return None


def export_file(export: Path, value: str) -> Path | None:
    """Resolve an explicit export-local locator, including a moved Windows tree."""
    if not value:
        return None
    p = Path(value)
    if p.is_file() and under(p, export):
        return p.resolve()
    normalized = value.replace("\\", "/")
    if not PureWindowsPath(value).is_absolute() and not Path(normalized).is_absolute():
        p = safe_child(export, normalized)
        return p if p.is_file() else None
    parts = normalized.split("/")
    for i, part in enumerate(parts):
        if part.casefold() == "source":
            p = safe_child(export, "/".join(parts[i:]))
            return p if p.is_file() else None
    return None


BLOCK_TYPES = {"OB": ("ORGANIZATION_BLOCK", "END_ORGANIZATION_BLOCK"),
               "FB": ("FUNCTION_BLOCK", "END_FUNCTION_BLOCK"),
               "FC": ("FUNCTION", "END_FUNCTION"),
               "DB": ("DATA_BLOCK", "END_DATA_BLOCK"), "UDT": ("TYPE", "END_TYPE")}
DECL = re.compile(r"^\s*(ORGANIZATION_BLOCK|FUNCTION_BLOCK|FUNCTION|DATA_BLOCK|TYPE)\s+(.+)$", re.I | re.M)


def validate_awl(path: Path, block: str, symbols: dict[str, str] | None = None) -> dict:
    if not path.is_file():
        return {"ok": False, "status": "MISSING"}
    try:
        text, enc = text_auto(path)
    except (ValueError, OSError) as e:
        return {"ok": False, "status": "READ_ERROR", "message": str(e)}
    match = re.fullmatch(r"(OB|FB|FC|DB|UDT)(\d+)", block, re.I)
    if not match:
        return {"ok": False, "status": "UNSUPPORTED_ID"}
    kind, num = match.group(1).upper(), int(match.group(2))
    start, end = BLOCK_TYPES[kind]
    # A file with two declarations is never a standalone source, even if one matches.
    code = re.sub(r"\(\*.*?\*\)", "", text, flags=re.S)
    code = re.sub(r"//[^\r\n]*", "", code)
    declarations = list(DECL.finditer(code))
    if len(declarations) != 1:
        return {"ok": False, "status": "NO_HEADER" if not declarations else "MULTI_BLOCK_SOURCE"}
    d = declarations[0]
    if d.group(1).upper() != start:
        return {"ok": False, "status": "WRONG_BLOCK_TYPE"}
    absolute = re.match(r"([A-Z]+)\s*(\d+)\b", d.group(2), re.I)
    if absolute:
        if absolute.group(1).upper() != kind or int(absolute.group(2)) != num:
            return {"ok": False, "status": "WRONG_BLOCK"}
    else:
        symbolic = re.match(r'"([^"\r\n]+)"', d.group(2))
        if not symbolic or (symbols or {}).get(symbolic.group(1)) != kind + str(num):
            return {"ok": False, "status": "SYMBOLIC_IDENTITY_UNPROVEN"}
    if len(re.findall(r"^\s*" + end + r"\s*;?\s*$", code, re.M | re.I)) != 1:
        return {"ok": False, "status": "TRUNCATED"}
    if kind != "UDT" and not re.search(r"^\s*BEGIN\s*$", code, re.M | re.I):
        return {"ok": False, "status": "NO_BODY"}
    return {"ok": True, "status": "VALID", "bytes": path.stat().st_size, "encoding": enc}


def norm_address(value: str) -> str:
    x = re.sub(r"\s+", "", value).upper()
    for a, b in (("PED", "PID"), ("PAD", "PQD"), ("PEW", "PIW"), ("PAW", "PQW"),
                 ("PEB", "PIB"), ("PAB", "PQB"), ("ED", "ID"), ("AD", "QD"),
                 ("EW", "IW"), ("AW", "QW"), ("EB", "IB"), ("AB", "QB"), ("E", "I"), ("A", "Q")):
        if re.match("^" + a + r"\d", x):
            return b + x[len(a):]
    return x


def parse_symbols(path: Path) -> list[dict]:
    text, _ = text_auto(path)
    rows = []
    for line_no, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        if len(line) < 40 or not re.match(r"^\s*\d{3}", line):
            continue
        name, address = line[4:28].strip(), line[28:40].strip()
        if name and address:
            rows.append(dict(symbol=name, address=address, address_norm=norm_address(address),
                             datatype=line[40:50].strip(), comment=line[50:].strip(), line=line_no))
    return rows
