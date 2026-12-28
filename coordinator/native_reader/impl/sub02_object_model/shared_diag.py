"""NET-03.04. Read active shared IM interface evidence, separately from I/O.

Three witnessed type families only. Require both sides of the relation,
the complete four-coordinate interface and independent bus corroboration.
No address allocation, fallback to SUBSTATN or synthetic HADDRES3 entries.
"""
import struct
from collections import defaultdict
from pathlib import Path

from coordinator.native_reader.impl.sub01_dbf import DbtReader, read_dbf_file
from .models import Diagnostic, ProjectObjectModel, SharedInterfaceAddress

# Device -> DBF domain, submodule ID base, object types in subslot order.
_PROFILES = {
    0x24179D: ("s7h0241x", 0x8000, (0x24179E, 0x24179F, 0x2417A0, 0x2417A1)),
    0x2417F4: ("s7h0241x", 0x8000, (0x2417F5, 0x2417F6, 0x2417F7, 0x2417F8)),
    0x241772: ("s7h0265x", 0x8100, (0x241773, 0x241774, 0x241775, 0x241775)),
}
_LIST, _NAME, _NUMBER = 0x1B60E, 0x1B31A, 0x1B324


def _check(ok, detail):
    """Reject the entire pair when any required evidence conflicts."""
    if not ok:
        raise ValueError(detail)


def _flags(blob):
    """Read unique little-endian module/submodule/byte tuples plus a final NUL."""
    _check(blob.endswith(b"\0") and len(blob) % 9 == 1, "list length")
    entries = {}
    for i, j, v in struct.iter_unpack("<IIB", blob[:-1]):
        _check((i, j) not in entries and v <= 1, "list coordinate")
        entries[i, j] = v
    result = [entries[1, j] for j in range(4)]
    _check(len(set(result)) == 1, "mixed interface flags")
    return result[0]


def _address(blob, sub, base, flag):
    """Use bytes 0..39 or 40..79. Bytes 29..31 have no proven meaning."""
    offset = 40 if sub else 0
    _check(len(blob) == (161 if sub else 41) and not blob[-1], "memo length")
    start, alt, zero, mode, size, reserved, stride, bit, ident, kind = struct.unpack_from(
        "<7iB3xII", blob, offset)
    _check((alt, zero, mode, size, reserved, stride) == (-1, 0, 65, 256, 0, 40), "layout")
    _check((ident, kind) == ((base + sub - 1, 3) if sub else (1, 1)), "submodule ID")
    _check(bit == flag and 0 <= start < 0x7FFF, "flag or address")
    return start, offset


def _memo_reader(root):
    """Index each required domain lazily. Ambiguous active rows cannot resolve."""
    cache = {}

    def fetch(obj, aid):
        """Return the block and its Tag4 payload for a unique instance key."""
        if obj.domain not in cache:
            path = root / obj.domain / "HATTRME1.DBF"
            table = read_dbf_file(path)
            _check(not table.truncated, "truncated " + obj.domain)
            index = defaultdict(list)
            for row in table.active_rows:
                index[int(row["IDM"]), int(row["ATTRIIDM"])].append(row)
            cache[obj.domain] = index, DbtReader(path.with_suffix(".DBT"))
        index, memo = cache[obj.domain]
        rows = index[obj.obj_id, aid]
        _check(len(rows) == 1 and int(rows[0]["ATTFORMATM"]) == 4, (obj.key(), hex(aid)))
        block = int(rows[0]["MEMOARRAYM"])
        return block, memo.read_block(block)

    return fetch


def collect(proj_dir: Path, model: ProjectObjectModel, stations: set) -> None:
    """Append checked pairs or one UNRESOLVED diagnostic per rejected pair."""
    links = defaultdict(list)
    for edge in model.hw_relations:
        if edge.rel_id == 0x14144D:
            links[edge.src_type, edge.src_id].append((edge.tgt_type, edge.tgt_id))
    if not any(t in _PROFILES for t, _ in links):
        return
    fetch = _memo_reader(proj_dir / "hOmSave7")
    objects, children, bus = defaultdict(list), defaultdict(list), defaultdict(list)
    for obj in model.hw_objects:
        objects[obj.key()].append(obj)
        if obj.moduln == 1:
            children[obj.unit_type, obj.unit_id].append(obj)
    for row in model.io_addresses:
        if row.is_diag:
            bus[row.effective_tod.obj_type, row.effective_tod.obj_id].append(row)

    def unique(key):
        """Resolve exactly one active object in the project."""
        # A POM station uses MODULN=-1 as a root, outside the slot convention.
        _check(len(objects[key]) == 1 and (key in stations or not objects[key][0].unplugged), key)
        return objects[key][0]

    def side(key):
        """Resolve station via device -> IO subsystem -> POM station."""
        dev = unique(key)
        domain, _, _ = _PROFILES[key[0]]
        _check(dev.domain == domain and dev.unit_type == 0x1417B3, "device domain")
        system = unique((dev.unit_type, dev.unit_id))
        # NET-03.08. The internal location range is 54..69 for this controller.
        _check(54 <= dev.dpsubsn <= 69 and system.dpsubsn == dev.dpsubsn, "IO system")
        sk = system.unit_type, system.unit_id
        _check(sk in stations, "station")
        raw = fetch(dev, _NAME)[1]
        _check(raw.endswith(b"\0") and raw.rstrip(b"\0") and b"\0" not in raw.rstrip(b"\0"), "name")
        name = raw.rstrip(b"\0").decode("latin1")
        tag, number, tail = struct.unpack("<IIB", fetch(dev, _NUMBER)[1])
        _check(tag == 1 and tail == 0 and 0 < number < 0x80000000, "number")
        return dev, unique(sk), name, number, _flags(fetch(dev, _LIST)[1])

    def records(current, other):
        """Bind the head and three children to the checked peer and station."""
        dev, station, name, number, flag = current
        peer, peer_station, _, _, _ = other
        domain, base, types = _PROFILES[dev.obj_type]
        head, = [o for o in children[dev.key()] if o.submodn == 0]
        owners = [head, *sorted(children[head.key()], key=lambda o: o.submodn)]
        _check([o.submodn for o in owners] == list(range(4)), "interface coordinates")
        for sub, obj in enumerate(owners):
            expected = "s7h0139x" if sub == 1 and base == 0x8000 else domain
            _check(unique(obj.key()).obj_type == types[sub] and obj.domain == expected, obj.key())
            aid = 0x1B31F if sub else 0x1B320
            block, blob = fetch(obj, aid)
            start, offset = _address(blob, sub, base, flag)
            actual = [(e.station_key, e.addr_typ, e.start_addr) for e in bus[obj.key()]]
            _check(actual == [(station.key(), 0, start)] * flag, "HADDRES3 conflict")
            yield SharedInterfaceAddress(
                station.obj_type, station.obj_id, dev.unit_id, dev.dpsubsn + 46, peer.dpsubsn + 46,
                dev.obj_type, dev.obj_id,
                name, number, dev.substatn, peer.obj_id, peer_station.name, sub,
                obj.obj_type, obj.obj_id, obj.domain, aid, block, offset, start, flag)

    done = set()
    for key in sorted(links):
        if key in done or key[0] not in _PROFILES:
            continue
        try:
            peer, = links[key]
            _check(key != peer and key[0] == peer[0] and links.get(peer) == [key], "peer")
            done.update((key, peer))
            a, b = side(key), side(peer)
            _check(a[1].key() != b[1].key() and a[2:4] == b[2:4] and a[4] != b[4], "pair")
            pair = [*records(a, b), *records(b, a)]
            model.shared_interface_addresses.extend(pair)
        except (KeyError, ValueError, TypeError, OSError, struct.error) as error:
            model.diagnostics.append(Diagnostic("UNRESOLVED", "shared IM", f"{key}: {error}"))
