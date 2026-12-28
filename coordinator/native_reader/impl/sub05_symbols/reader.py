"""Sequential Classic YDBs reader, scoped to the 23 pairs of SPEC-05-06.

Use decoded DBF fields from sub01. Keep source fields including uninterpreted
flags in each row. Neither the MDX index nor a STEP 7 installation is used.
"""

from collections import Counter, defaultdict
from pathlib import Path

from coordinator.native_reader.impl.sub01_dbf.dbf_reader import read_dbf_file

PREFIX = {2: "I", 3: "Q", 4: "M", 5: "DB", 8: "T", 9: "C", 12: "FC", 13: "FB",
          14: "SFC", 15: "SFB", 17: "VAT", 18: "OB", 19: "UDT", 23: "PI", 24: "PQ"}
GERMAN = {**PREFIX, 2: "E", 3: "A", 9: "Z", 23: "PE", 24: "PA"}
TYPES = {2: (1, 3, 4), 3: (1, 3), 4: (1, 2, 3, 4), 8: (0,), 9: (0,),
         23: (3, 4), 24: (3, 4), **{op: (5,) for op in (5, 12, 13, 14, 15, 17, 18, 19)}}
SUFFIX = ("", "", "B", "W", "D", "")
CORRUPT = "CORRUPT_DBF_OR_ID"


def decode(row):
    """Return both mnemonics and a four-integer key. Invalid rows stay unindexed."""
    result = dict(raw=row, name=row.get("_SKZ", ""), comment=row.get("_COMMENT", ""),
                  key=None, iec="", german="", statuses=[])
    try:
        op, kind, byte, bit = [int(row[k]) for k in ("_OPCODE", "_OPTYPE", "_OPBYTEO", "_OPBITO")]
    except (ValueError, KeyError):
        result["statuses"].append(CORRUPT)
        return result
    if (op, kind) == (-1, -1):
        result["statuses"].append("EMPTY_OPERAND_ROW")
    elif kind not in TYPES.get(op, ()):
        result["statuses"].append("INVALID_OPCODE_OR_OPTYPE")
    elif (kind == 1 and not 0 <= bit <= 7) or (kind != 1 and bit != -1):
        result["statuses"].append("INVALID_BIT_OFFSET")
    elif byte < 0:
        result["statuses"].append(CORRUPT)
    else:
        result["key"] = (op, kind, byte, bit)
        tail = f"{SUFFIX[kind]} {byte}" + (f".{bit}" if kind == 1 else "")
        result.update(iec=PREFIX[op] + tail, german=GERMAN[op] + tail)
    return result


def _dbf(path, required):
    """Reject truncated tables and absent required columns before using rows."""
    table = read_dbf_file(path)
    if table.truncated or not required.issubset(table.field_names):
        raise ValueError(path)
    return table


def _load_table(base, entry, table):
    """Limit _DBPATH to one child of YDBs. Validate ID before publishing rows."""
    folder = entry.get("_DBPATH") or str(table["id"])
    if Path(folder).name != folder or folder in (".", "..") or ":" in folder:
        raise ValueError("invalid table path")
    directory = (base / folder).resolve()
    if directory.parent != base or any((directory / f).resolve().parent != directory
                                       for f in ("SYMLIST.DBF", "SYMLIST.ID")):
        raise ValueError("external table")
    if not (directory / "SYMLIST.DBF").is_file():
        table["statuses"].append("MISSING_SYMLIST_TABLE")
        return
    data = _dbf(directory / "SYMLIST.DBF",
                {"_ID", "_SKZ", "_OPCODE", "_OPTYPE", "_OPBYTEO", "_OPBITO"})
    counter = (directory / "SYMLIST.ID").read_bytes()
    high = int.from_bytes(counter, "little") if len(counter) == 4 else -1
    if high < max((int(row["_ID"]) for row in data.active_rows), default=0):
        raise ValueError("invalid SYMLIST.ID")
    if "_PARID" in data.field_names and any(int(r["_PARID"]) != table["id"] for r in data.active_rows):
        raise ValueError("unexpected symbol parent")
    rows = [decode(row) for row in data.active_rows]
    addresses = Counter(r["key"] for r in rows if r["key"] is not None)
    names = Counter(r["name"].strip().upper() for r in rows if r["name"].strip())
    if any(v > 1 for v in addresses.values()):
        table["statuses"].append("DUPLICATE_OPERAND_ADDRESS")
    if any(v > 1 for v in names.values()):
        table["statuses"].append("DUPLICATE_SYMBOL_NAME")
    table.update(rows=rows, high_water=high, rejected_deleted_row=len(data.deleted_rows))


def read_symbols(project_dir, active_res_ids):
    """Read one project using active RES IDs from the same object model.

    Return JSON-ready tables in physical order. Bad tables are isolated, and
    missing or malformed catalogs carry a diagnostic even when no rows survive.
    """
    project = Path(project_dir).resolve()
    result = dict(tables=[], statuses=[], rejected_deleted_symlist=0)
    try:
        base = (project / "YDBs").resolve()
        if base.parent != project or any((base / name).resolve().parent != base
                                         for name in ("SYMLISTS.DBF", "YLNKLIST.DBF")):
            raise ValueError("external catalog")
        catalog = _dbf(base / "SYMLISTS.DBF", {"_ID", "_DELETED", "_DBPATH"})
        links = _dbf(base / "YLNKLIST.DBF", {"SOT", "SOI", "TOT", "TOI", "RID"})
        owners = defaultdict(list)
        for link in links.active_rows:
            if tuple(int(link[k]) for k in ("SOT", "RID", "TOT")) == (0x113001, 25, 0x144101):
                owners[int(link["SOI"])].append(int(link["TOI"]))
    except FileNotFoundError:
        result["statuses"].append("MISSING_SYMLISTS_OR_YLNKLIST")
        return result
    except (OSError, ValueError, RuntimeError):
        result["statuses"].append(CORRUPT)
        return result
    result["rejected_deleted_symlist"] = len(catalog.deleted_rows)
    for entry in catalog.active_rows:
        if entry["_DELETED"].upper() == "T":
            result["rejected_deleted_symlist"] += 1
            continue
        table = dict(raw=entry, rows=[], statuses=[], res_ids=[], id=None)
        result["tables"].append(table)
        try:
            tid = int(entry["_ID"])
            table.update(id=tid, res_ids=sorted(set(owners[tid]).intersection(active_res_ids)))
            if not table["res_ids"]:
                table["statuses"].append("ORPHAN_SYMLIST_NO_RES_LINK")
            _load_table(base, entry, table)
        except (OSError, ValueError, RuntimeError):
            table["statuses"].append(CORRUPT)
    return result
