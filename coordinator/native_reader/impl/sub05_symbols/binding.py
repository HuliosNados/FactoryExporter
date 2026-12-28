"""Join program-local YDBs symbols to station I/O without guessing by table order."""

from collections import defaultdict
from pathlib import Path

from coordinator.native_reader.impl.sub02_object_model.models import RES_OFFLINE_TYPE, V1_STATION_TYPES
from .reader import read_symbols


def station_resources(model):
    """Follow reciprocal 10h/11h and Unit ancestors within one project.

    Cyclic, missing or ambiguous object keys cannot prove a station binding.
    Keep all distinct programs so callers can reject ambiguous ownership.
    """
    objects = defaultdict(list)
    for obj in model.hw_objects:
        objects[obj.key()].append(obj)
    reverse = {(l.obj_type, l.obj_id, res.res_id)
               for res in model.res_entries for l in res.links if l.rel_id == 17}
    stations = defaultdict(set)
    for edge in model.hw_relations:
        if edge.rel_id != 16 or edge.tgt_type != RES_OFFLINE_TYPE:
            continue
        key = edge.src_type, edge.src_id
        if (*key, edge.tgt_id) not in reverse:
            continue
        seen = set()
        while key not in seen and len(objects[key]) == 1:
            seen.add(key)
            if key[0] in V1_STATION_TYPES:
                stations[key].add(edge.tgt_id)
                break
            obj = objects[key][0]
            key = obj.unit_type, obj.unit_id
    return stations


def _index(tables):
    """Keep every valid I/Q or peripheral symbol at the same starting byte."""
    index = defaultdict(list)
    for table in tables:
        for row in table["rows"]:
            if row["key"] is None:
                continue
            op, kind, byte, bit = row["key"]
            if op not in (2, 3, 23, 24):
                continue
            width = {1: 1, 2: 1, 3: 2, 4: 4}[kind]
            direction = "IN" if op in (2, 23) else "OUT"
            index[direction, byte].append(dict(
                table_id=table["id"], row_id=row["raw"]["_ID"], name=row["name"],
                comment=row["comment"], operand=row["iec"], byte=byte, bit=bit,
                width_bytes=width, peripheral=op in (23, 24)))
    return index


def _annotate(node, index):
    """Attach fully contained signals to both module views. Exclude diagnostics."""
    for io in node.get("io", []):
        if io["area"] not in ("I", "Q", "PIW", "PQW"):
            continue
        start = io["start_byte"]
        end = start + io["length_bytes"]
        io["symbols"] = [s for byte in range(start, end)
                         for s in index.get((io["direction"], byte), ())
                         if byte + s["width_bytes"] <= end]
    for child in node.get("children", []):
        _annotate(child, index)


def with_symbols(model):
    """Return a fresh readable view. Never mutate the model or the project.

    Unattached rows stay in symbol_catalog, including standalone programs.
    Only a single proven station program can supply labels without CPU context.
    """
    view = model.to_readable_dict()
    catalog = read_symbols(Path(model.s7p_path).parent, {r.res_id for r in model.res_entries})
    view["symbol_catalog"] = catalog
    tables = catalog["tables"]
    for program in view["s7_programs"]:
        program["symbol_table_ids"] = [t["id"] for t in tables if program["id"] in t["res_ids"]]
    owners = station_resources(model)
    for station in view["stations"]:
        root = station["hardware_tree"]
        ids = sorted(owners[int(root["obj_type"], 16), root["obj_id"]])
        station["symbol_program_ids"] = ids
        if len(ids) != 1:
            station["symbol_status"] = "AMBIGUOUS_PROGRAM" if ids else "NO_PROGRAM"
            continue
        linked = [t for t in tables if ids[0] in t["res_ids"]]
        station["symbol_table_ids"] = [t["id"] for t in linked]
        if len(linked) != 1 or len(linked[0]["res_ids"]) != 1:
            station["symbol_status"] = "AMBIGUOUS_TABLE" if linked else "NO_TABLE"
            continue
        if "high_water" not in linked[0]:
            station["symbol_status"] = "TABLE_ERROR"
            continue
        station["symbol_status"] = "BOUND"
        index = _index(linked)
        for node in [root, *station["modules_with_io"]]:
            _annotate(node, index)
    return view
