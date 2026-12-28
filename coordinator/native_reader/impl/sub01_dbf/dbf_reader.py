"""Read-only dBASE III/IV DBF table parser (Subsystem 01: 6/6 CLOSED).

Contract:
  - 32-byte header: u32 num_records @+4, u16 hdr_len @+8, u16 rec_len @+10.
  - 32-byte field descriptors from +32 until 0x0D terminator or hdr_len.
  - Record byte 0 is deletion marker: 0x2A ('*') = deleted, 0x20 (' ') = active.
  - Preserves both `active_rows` and `deleted_rows` separately so callers can
    enforce `.NOT. DELETED()` BEFORE following memo or KNIL file offsets.
  - Strict truncation detection when `hdr_len` or `rec_len` exceeds file bytes.

Pure Python standard library; strictly read-only.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class DbfField:
    """Single DBF column descriptor."""

    name: str
    field_type: str
    length: int
    decimals: int


@dataclass
class DbfTable:
    """Parsed DBF table with active and deleted rows separated."""

    source: str
    fields: list[DbfField] = field(default_factory=list)
    active_rows: list[dict[str, str]] = field(default_factory=list)
    deleted_rows: list[dict[str, str]] = field(default_factory=list)
    declared_records: int = 0
    truncated: bool = False

    @property
    def field_names(self) -> list[str]:
        """Return uppercase column names in physical order."""
        return [f.name for f in self.fields]


def parse_dbf_bytes(data: bytes, source_label: str = "<memory>") -> DbfTable:
    """Parse raw DBF bytes into a DbfTable without mutating source data.

    Raises ValueError on headers shorter than 32 bytes or invalid header/record
    geometry. Sets `truncated=True` if physical file ends before `declared_records`.
    """
    if len(data) < 32:
        raise ValueError(f"Truncated DBF header in {source_label}: len={len(data)}")

    num_rec = struct.unpack_from("<I", data, 4)[0]
    hdr_len, rec_len = struct.unpack_from("<HH", data, 8)
    if hdr_len < 32 or rec_len < 1 or hdr_len > len(data):
        raise ValueError(
            f"Invalid DBF geometry in {source_label}: hdr_len={hdr_len}, rec_len={rec_len}, size={len(data)}"
        )

    fields: list[DbfField] = []
    pos = 32
    while pos + 32 <= hdr_len and data[pos] != 0x0D:
        raw_name = data[pos : pos + 11].split(b"\x00", 1)[0]
        fname = raw_name.decode("latin-1", errors="replace").strip().upper()
        ftype = chr(data[pos + 11])
        flen = data[pos + 16]
        fdec = data[pos + 17]
        fields.append(DbfField(name=fname, field_type=ftype, length=flen, decimals=fdec))
        pos += 32

    active_rows: list[dict[str, str]] = []
    deleted_rows: list[dict[str, str]] = []
    truncated = False
    off = hdr_len
    for _ in range(num_rec):
        if off + rec_len > len(data):
            truncated = True
            break
        rec = data[off : off + rec_len]
        is_deleted = rec[0] == 0x2A
        row: dict[str, str] = {}
        fpos = 1
        for fld in fields:
            val = rec[fpos : fpos + fld.length].decode("latin-1", errors="replace").strip("\x00 ")
            row[fld.name] = val
            fpos += fld.length
        if is_deleted:
            deleted_rows.append(row)
        else:
            active_rows.append(row)
        off += rec_len

    return DbfTable(
        source=source_label,
        fields=fields,
        active_rows=active_rows,
        deleted_rows=deleted_rows,
        declared_records=num_rec,
        truncated=truncated,
    )


def read_dbf_file(path: Path) -> DbfTable:
    """Read and parse a DBF file from disk strictly in read-only mode."""
    return parse_dbf_bytes(path.read_bytes(), str(path))
