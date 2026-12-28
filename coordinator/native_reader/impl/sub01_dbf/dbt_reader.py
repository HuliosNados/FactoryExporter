"""Read-only CodeBase / dBASE IV memo file (`*.DBT`) reader (Subsystem 01).

Contract (K2C3-01, K2C3-05, OBJ_K4_01):
  - File header +20 (`<H`): block size (default 512 when absent/invalid).
  - Empty dBASE IV / CodeBase stubs may be 0 or 24 bytes (observed on
    `S7HDPSSX/HATTRME1.DBT`); treated cleanly as empty without error.
  - dBASE IV memo block at `block_no * block_size`:
      +0x00 signature `0x0008FFFF` (`<I`)
      +0x04 total_len (`<I`, includes 8-byte header)
      +0x08 payload bytes (`total_len - 8` bytes)
  - Legacy fallback: dBASE III terminator `0x1A 0x1A` when signature differs.

Pure Python standard library; strictly read-only.
"""

from __future__ import annotations

import struct
from pathlib import Path


_VALID_BLOCK_SIZES = frozenset({64, 128, 256, 512, 1024, 2048, 4096})
_DBASE4_MEMO_SIG = 0x0008FFFF


class DbtReader:
    """Read-only random-access reader for dBASE III/IV `.DBT` memo blobs."""

    def __init__(self, dbt_path: Path | None) -> None:
        self.path = dbt_path
        self.data = dbt_path.read_bytes() if (dbt_path is not None and dbt_path.is_file()) else b""
        self.is_empty_stub = len(self.data) < 512
        if len(self.data) >= 22:
            bsize = struct.unpack_from("<H", self.data, 20)[0]
            self.block_size = bsize if bsize in _VALID_BLOCK_SIZES else 512
        else:
            self.block_size = 512

    @classmethod
    def from_bytes(cls, data: bytes, source_label: str = "<memory>") -> DbtReader:
        """Construct a DbtReader from raw in-memory bytes (for tests)."""
        inst = cls.__new__(cls)
        inst.path = Path(source_label)
        inst.data = data
        inst.is_empty_stub = len(data) < 512
        if len(data) >= 22:
            bsize = struct.unpack_from("<H", data, 20)[0]
            inst.block_size = bsize if bsize in _VALID_BLOCK_SIZES else 512
        else:
            inst.block_size = 512
        return inst

    def read_block(self, block_no: int) -> bytes:
        """Return raw memo payload for `block_no`, or empty bytes when absent/OOB."""
        if block_no <= 0 or not self.data or self.is_empty_stub:
            return b""
        off = block_no * self.block_size
        if off + 8 > len(self.data):
            return b""
        sig, total_len = struct.unpack_from("<II", self.data, off)
        if sig == _DBASE4_MEMO_SIG and total_len >= 8 and off + total_len <= len(self.data):
            return self.data[off + 8 : off + total_len]
        # dBASE III fallback terminated by 0x1A 0x1A.
        end = self.data.find(b"\x1a\x1a", off)
        if end != -1:
            return self.data[off:end]
        return b""
