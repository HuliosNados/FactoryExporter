"""Bind `S7NONFGX.tab` NetPro graph and PROFINET IO data to Subsystem 02 stations.

Implements `SPEC-03-07`, `SPEC-03-09`, and `SPEC-03-14`:
  - Verifies hardware `0x40`, `0x141431`, and `0x0A` edges against Unit-ancestor
    station ownership without inferring links from IP/MAC equality.
  - Evaluates `IPActive` (`S7hcom_x!0x1001D71D`) on all Ethernet (`0x145203`)
    nodes and flags order-sensitive dual-`0x40` nodes explicitly.
  - Maps PROFINET IO controllers (`0x141426`) and devices (`0x141431` / `0x40` /
    `0x141440` for `0x1417FF` I-devices) to their verified Ethernet nodes on the
    same subnet.

Pure Python stdlib + `impl.sub01_dbf` + `impl.sub02_object_model`. Zero imports
from `research/`.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any, Callable

from coordinator.native_reader.impl.sub01_dbf import read_dbf_file
from coordinator.native_reader.impl.sub02_object_model import MetadataCatalog
from coordinator.native_reader.impl.sub02_object_model.models import ProjectObjectModel
from .archive import ETHERNET_NODE_TYPE, NetProError, read_netpro
from .profinet import PROFINET_SYSTEM_TYPE, read_profinet_extensions

PG_STATION_TYPE = 0x145503
IDEVICE_TYPE = 0x1417FF
HMI_IE_CP_TYPE = 0x12E1867


def eval_ipactive_1001d71d(
    linked_41: list[int] | None,
    linked_0b: list[int] | None,
    get_net_protocols: Callable[[int], str | None],
    get_byte_attr: Callable[[int], int | None],
) -> int:
    """Replicate `S7hcom_x.dll!0x1001D71D` `IPActive` helper (`SPEC-03-09`)."""
    if linked_41 is None:
        return 0
    chosen = linked_41 if len(linked_41) > 0 else (linked_0b or [])
    if not chosen:
        return 0
    target_type = chosen[0]
    if target_type == PG_STATION_TYPE:
        val = get_byte_attr(0xFDF)
        return 1 if (val is not None and (val & 0xFF) == 1) else 0

    proto = get_net_protocols(target_type)
    if not proto or "IP" not in proto:
        return 0
    val = get_byte_attr(0xFEA)
    if val is None:
        return 1
    return 1 if (val & 0xFF) != 0 else 0


def _unit_ancestors(
    start: tuple[int, int],
    parents: dict[tuple[int, int], tuple[int, int]],
) -> set[tuple[int, int]]:
    """Walk `Unit` parent links, raising on cycles."""
    seen: set[tuple[int, int]] = set()
    cur = start
    while cur in parents:
        if cur in seen:
            raise NetProError("CORRUPT_NETPRO_RECIPROCAL_LINK", f"Unit cycle at {cur}")
        seen.add(cur)
        cur = parents[cur]
    return seen


def _scan_hw_graph(project_dir: Path) -> tuple[
    dict[tuple[int, int], tuple[int, int]],
    dict[tuple[int, int], tuple[int, int]],
    dict[tuple[tuple[int, int], int], list[tuple[int, int]]],
    dict[tuple[tuple[int, int], int], list[tuple[int, int]]],
]:
    """Read active `HOBJECT1` and `HRELATI1` across all `hOmSave7` domains."""
    hdir = project_dir / "hOmSave7"
    parents: dict[tuple[int, int], tuple[int, int]] = {}
    locations: dict[tuple[int, int], tuple[int, int]] = {}
    sources: dict[tuple[tuple[int, int], int], list[tuple[int, int]]] = defaultdict(list)
    targets: dict[tuple[tuple[int, int], int], list[tuple[int, int]]] = defaultdict(list)

    if not hdir.is_dir():
        return parents, locations, sources, targets

    for f in sorted(hdir.glob("*/HOBJECT1.DBF")):
        tbl = read_dbf_file(f)
        if tbl.truncated:
            raise ValueError(f"truncated DBF: {f}")
        for r in tbl.active_rows:
            k = (int(r["OBJTYP"]), int(r["ID"]))
            parents[k] = (int(r["UNITTYP"]), int(r["UNITID"]))
            locations[k] = (int(r["MODULN"] or 0), int(r["SUBMODN"] or 0))

    for f in sorted(hdir.glob("*/HRELATI1.DBF")):
        tbl = read_dbf_file(f)
        if tbl.truncated:
            raise ValueError(f"truncated DBF: {f}")
        for r in tbl.active_rows:
            rid = int(r["RELID"])
            if rid in (0x40, 0x141431, 0x141440, 0x14144D, 0x141426, 0x0A):
                src = (int(r["SOBJTYP"]), int(r["SOBJID"]))
                dst = (int(r["TOBJTYP"]), int(r["TOBJID"]))
                sources[dst, rid].append(src)
                targets[src, rid].append(dst)
    return parents, locations, sources, targets


def with_netpro(
    model: ProjectObjectModel,
    catalog: MetadataCatalog,
    *,
    view: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Attach `netpro_catalog` and per-station `netpro` projections to readable JSON.

    Never mutates `model` or project files on disk. Can wrap an existing `view`
    returned by `impl.sub05_symbols.with_symbols(model)` so `--symbols --netpro`
    composes cleanly.
    """
    out = view if view is not None else model.to_readable_dict()
    project_dir = Path(model.s7p_path).resolve().parent
    netpro = read_netpro(project_dir)

    if netpro["statuses"]:
        out["netpro_catalog"] = netpro
        for st in out["stations"]:
            st["netpro"] = {"status": netpro["statuses"][0], "nodes": [], "profinet_io_systems": [], "shared_devices": []}
        return out

    try:
        profinet = read_profinet_extensions(project_dir, model)
        parents, locations, sources, targets = _scan_hw_graph(project_dir)
    except NetProError as exc:
        netpro["statuses"].append(exc.code)
        netpro["error_detail"] = exc.detail
        out["netpro_catalog"] = netpro
        return out
    except (OSError, ValueError) as exc:
        netpro["statuses"].append("UNRESOLVED_HW_NETPRO_OWNER")
        netpro["error_detail"] = str(exc)
        out["netpro_catalog"] = netpro
        return out

    netpro["warnings"].extend(profinet["warnings"])
    netpro["cpnadr_summary"] = profinet["cpnadr_summary"]
    netpro["proxy_type_matches"] = profinet["proxy_type_matches"]

    endpoints: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)
    node_station: dict[tuple[int, int], tuple[int, int]] = {}
    node_subnet: dict[tuple[int, int], tuple[int, int] | None] = {}
    nodes_by_station: dict[tuple[int, int], list[dict[str, Any]]] = defaultdict(list)
    link_counts = {"rid_0x40": 0, "rid_0x141431": 0, "rid_0x0a": 0, "pg_without_0x0a": 0}

    for node in netpro["nodes"]:
        nkey = (int(node["obj_type"], 16), node["obj_id"])
        st_info = node["station"]
        st_key = (int(st_info["obj_type"], 16), st_info["obj_id"])
        sub_info = node["subnet"]
        sub_key = (int(sub_info["obj_type"], 16), sub_info["obj_id"]) if sub_info else None
        node_station[nkey] = st_key
        node_subnet[nkey] = sub_key

        first_40 = sources[nkey, 0x40]
        pn_31 = sources[nkey, 0x141431]
        st_0a = sources[nkey, 0x0A]
        if len(first_40) > 2 or len(pn_31) > 1 or bool(first_40) != bool(st_0a):
            raise NetProError("UNRESOLVED_HW_NETPRO_OWNER", f"unexpected HW link arity on node {nkey}")
        if first_40:
            if st_0a != [st_key]:
                raise NetProError("UNRESOLVED_HW_NETPRO_OWNER", f"station 0x0A mismatch on node {nkey}")
            link_counts["rid_0x0a"] += 1
        else:
            if st_info["class_name"] != "PGStation":
                raise NetProError("UNRESOLVED_HW_NETPRO_OWNER", f"non-PG node {nkey} missing 0x40/0x0A")
            link_counts["pg_without_0x0a"] += 1

        for hw_src in first_40 + pn_31:
            if st_key not in _unit_ancestors(hw_src, parents):
                raise NetProError("UNRESOLVED_HW_NETPRO_OWNER", f"Unit/station conflict for {hw_src} -> {nkey}")
        if pn_31 and nkey[0] != ETHERNET_NODE_TYPE:
            raise NetProError("UNRESOLVED_HW_NETPRO_OWNER", f"0x141431 targets non-Ethernet node {nkey}")

        link_counts["rid_0x40"] += len(first_40)
        link_counts["rid_0x141431"] += len(pn_31)
        node["hw_owners_0x40"] = [
            {"obj_type": hex(s[0]), "obj_id": s[1], "slot": locations.get(s, (0, 0))[0], "subslot": locations.get(s, (0, 0))[1]}
            for s in first_40
        ]
        node["hw_owners_0x141431"] = [
            {"obj_type": hex(s[0]), "obj_id": s[1], "slot": locations.get(s, (0, 0))[0], "subslot": locations.get(s, (0, 0))[1]}
            for s in pn_31
        ]

        if nkey[0] == ETHERNET_NODE_TYPE:
            eth = node["ethernet"]
            owner_types = [s[0] for s in first_40]
            fdf_val = eth["fdf_pg_ip_active_byte"]
            fea_val = eth["fea_ip_active_byte"]

            def get_proto(ot: int) -> str | None:
                return catalog.get_type_attribute(ot, "NET_PROTOCOLS")

            def get_byte(aid: int) -> int:
                return fdf_val if aid == 0xFDF else fea_val

            ip_active = eval_ipactive_1001d71d(owner_types, [st_key[0]], get_proto, get_byte)
            if not owner_types:
                branch = "pg_station_0x145503"
            elif len(owner_types) == 1:
                p0 = get_proto(owner_types[0])
                if p0 and "IP" in p0:
                    branch = "single_0x40_with_ip"
                else:
                    branch = "single_0x40_no_ip"
                    if owner_types[0] == HMI_IE_CP_TYPE or catalog.classify_scope(owner_types[0]) != "IN_SCOPE":
                        eth["statuses"].append("OUT_OF_SCOPE_STATION_OR_PROXY")
                        netpro["warnings"].append({
                            "code": "OUT_OF_SCOPE_STATION_OR_PROXY",
                            "node_id": nkey[1],
                            "owner_type": hex(owner_types[0]),
                        })
            else:
                branch = "dual_0x40_order_sensitive"
                protos = [get_proto(t) for t in owner_types]
                has_ip_flags = [bool(p and "IP" in p) for p in protos]
                if any(has_ip_flags) and not all(has_ip_flags):
                    eth["statuses"].append("AMBIGUOUS_DUAL_0X40_IPACTIVE_ORDER")
                    netpro["warnings"].append({
                        "code": "AMBIGUOUS_DUAL_0X40_IPACTIVE_ORDER",
                        "node_id": nkey[1],
                        "owner_types": [hex(t) for t in owner_types],
                    })
            eth["ip_active"] = ip_active
            eth["ip_active_branch"] = branch

            for hw_src in (pn_31 or first_40):
                for anc in _unit_ancestors(hw_src, parents):
                    endpoints[anc].append(nkey)

        nodes_by_station[st_key].append(node)

    # Bind PROFINET IO controllers (0x1417B3 -> 0x141426) and 224 devices to Ethernet nodes.
    controllers: dict[tuple[int, int], tuple[int, int]] = {}
    systems_by_station: dict[tuple[int, int], list[dict[str, Any]]] = defaultdict(list)
    sys_dict_by_id: dict[int, dict[str, Any]] = {}

    for sys_item in profinet["io_systems"]:
        sys_key = (PROFINET_SYSTEM_TYPE, sys_item["system_id"])
        ctrl_targets = targets[sys_key, 0x141426]
        if len(ctrl_targets) != 1 or len(endpoints[ctrl_targets[0]]) != 1:
            raise NetProError("UNRESOLVED_HW_NETPRO_OWNER", f"controller 0x141426 unresolved for {sys_key}")
        ctrl_hw = ctrl_targets[0]
        ctrl_node = endpoints[ctrl_hw][0]
        st_key = sys_item["station_key"]
        if node_station[ctrl_node] != st_key or parents.get(sys_key) != st_key:
            raise NetProError("UNRESOLVED_HW_NETPRO_OWNER", f"controller station conflict for {sys_key}")
        controllers[sys_key] = ctrl_node
        entry = {
            "system_id": sys_item["system_id"],
            "io_system_number": sys_item["io_system_number"],
            "dpsubsn": sys_item["dpsubsn"],
            "controller_hw": {"obj_type": hex(ctrl_hw[0]), "obj_id": ctrl_hw[1]},
            "controller_node": {"obj_type": hex(ctrl_node[0]), "obj_id": ctrl_node[1]},
            "subnet": (
                {"obj_type": hex(node_subnet[ctrl_node][0]), "obj_id": node_subnet[ctrl_node][1]}  # type: ignore[index]
                if node_subnet[ctrl_node]
                else None
            ),
            "devices": [],
        }
        sys_dict_by_id[sys_item["system_id"]] = entry
        systems_by_station[st_key].append(entry)

    for dev_item in profinet["io_devices"]:
        dev_key = dev_item["key"]
        sys_key = parents[dev_key]
        ctrl_node = controllers[sys_key]
        if dev_key[0] == IDEVICE_TYPE:
            if_targets = targets[dev_key, 0x141440]
            if len(if_targets) != 1 or len(endpoints[if_targets[0]]) != 1 or endpoints[dev_key]:
                raise NetProError("UNRESOLVED_HW_NETPRO_OWNER", f"I-device 0x141440 unresolved on {dev_key}")
            dev_node = endpoints[if_targets[0]][0]
            if dev_node != ctrl_node:
                raise NetProError("UNRESOLVED_HW_NETPRO_OWNER", f"I-device node mismatch on {dev_key}")
            route = "0x141440"
        else:
            if len(endpoints[dev_key]) != 1:
                raise NetProError("UNRESOLVED_HW_NETPRO_OWNER", f"device endpoint unresolved on {dev_key}")
            dev_node = endpoints[dev_key][0]
            if dev_node == ctrl_node:
                raise NetProError("UNRESOLVED_HW_NETPRO_OWNER", f"unexpected controller alias on {dev_key}")
            route = "0x141431" if sources[dev_node, 0x141431] else "0x40"

        if not node_subnet[dev_node] or node_subnet[dev_node] != node_subnet[ctrl_node]:
            raise NetProError("CORRUPT_NETPRO_RECIPROCAL_LINK", f"device/controller subnet mismatch on {dev_key}")
        if node_station[dev_node] != node_station[ctrl_node]:
            raise NetProError("UNRESOLVED_HW_NETPRO_OWNER", f"device/controller station mismatch on {dev_key}")

        sys_dict_by_id[dev_item["system_id"]]["devices"].append({
            "obj_type": dev_item["obj_type"],
            "obj_id": dev_item["obj_id"],
            "domain": dev_item["domain"],
            "device_number": dev_item["device_number"],
            "substatn": dev_item["substatn"],
            "substatn_matches_1b324": dev_item["substatn_matches_1b324"],
            "ethernet_node_id": dev_node[1],
            "controller_node_id": ctrl_node[1],
            "route_rel_id": route,
            "scope": dev_item["scope"],
        })

    shared_by_station: dict[tuple[int, int] | None, list[dict[str, Any]]] = defaultdict(list)
    for sd in profinet["shared_devices"]:
        st_k = sd.pop("station_key", None)
        shared_by_station[st_k].append(sd)

    netpro["hw_link_summary"] = link_counts
    netpro["profinet_summary"] = {
        "io_systems": len(profinet["io_systems"]),
        "io_devices": len(profinet["io_devices"]),
        "shared_devices": len(profinet["shared_devices"]),
    }
    out["netpro_catalog"] = netpro

    for station in out["stations"]:
        root = station["hardware_tree"]
        st_key = (int(root["obj_type"], 16), root["obj_id"])
        station["netpro"] = {
            "status": "BOUND" if nodes_by_station[st_key] else "NO_NETPRO_NODES",
            "nodes": [
                {
                    "obj_type": n["obj_type"],
                    "obj_id": n["obj_id"],
                    "transport": n["transport"],
                    "label": n["label"],
                    "subnet": n["subnet"],
                    "hw_owners_0x40": n["hw_owners_0x40"],
                    "hw_owners_0x141431": n["hw_owners_0x141431"],
                    **({"ethernet": n["ethernet"]} if "ethernet" in n else {}),
                    **({"bus_address": n["bus_address"]} if "bus_address" in n else {}),
                }
                for n in nodes_by_station[st_key]
            ],
            "profinet_io_systems": systems_by_station[st_key],
            "shared_devices": shared_by_station[st_key],
        }
    return out
