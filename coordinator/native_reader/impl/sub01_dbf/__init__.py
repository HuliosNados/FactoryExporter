"""Read-only dBASE III/IV (DBF) and Memo (DBT) parser for Subsystem 01.

Implements the canonical offline DBF/DBT contract (Subsystem 01: 6/6 CLOSED)
with explicit separation of active and deleted rows (`.NOT. DELETED()`, byte
`0x2A`) and safe handling of empty DBT stubs (< 512 bytes).
"""

from .dbf_reader import DbfField, DbfTable, parse_dbf_bytes, read_dbf_file
from .dbt_reader import DbtReader

__all__ = [
    "DbfField",
    "DbfTable",
    "DbtReader",
    "parse_dbf_bytes",
    "read_dbf_file",
]
