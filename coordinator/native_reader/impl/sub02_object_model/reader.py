"""High-level read-only `ObjectModelReader` and cross-manager dispatcher.

Implements SPEC-02-12 and SPEC-02-18:
  - Orchestrates `.s7p` -> `POM link.lnk` -> `CExtRefShelf XML` -> `RES` ->
    `S7B` -> `hOmSave7` hardware domains -> `HADDRES3 v21` -> `BGR Tag4` ->
    `PAE/PAA`.
  - Sets `incomplete_graph = True` whenever any `UNRESOLVED` or
    `OUT_OF_SCOPE_*` diagnostic occurs (never silently treating unknown as empty).
  - Provides `get_linked_objects()` cross-manager dispatch matching
    `AUTGetLinkedObjects` routing across POM, RES, S7B, and HWH; explicitly
    marks the 18 unverified `s7hkcomx.dll` types as `UNRESOLVED` + `INCOMPLETE_GRAPH`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .hardware import read_hardware_domains
from .shared_diag import collect as collect_shared_interfaces
from .knil import filter_knil_records
from .metadata import MetadataCatalog
from .res_s7b import read_res_offline, read_s7b_folders
from .s7p_pom import parse_s7p_header, read_extref_xmls, read_pom_links
from .models import (
    RELID_PROJECT_TO_STATION,
    RES_OFFLINE_TYPE,
    ROOT_PROJECT_TYPE,
    S7B_FOLDER_TYPE,
    UNVERIFIED_S7HKCOMX_TYPES,
    V1_STATION_TYPES,
    Diagnostic,
    ProjectObjectModel,
    TagTOD,
)


_INCOMPLETE_TRIGGERS = frozenset(
    {
        "OUT_OF_SCOPE_SIMOTION_STARTER",
        "OUT_OF_SCOPE_HMI",
        "OUT_OF_SCOPE_SPECIAL",
        "MISSING_FILE_AT_PROVEN_PATH",
        "UNRESOLVED",
        "INCOMPLETE_GRAPH",
    }
)


class ObjectModelReader:
    """Experimental read-only Classic S7-300/S7-400 Subsystem 02 reader."""

    def __init__(self, catalog: MetadataCatalog) -> None:
        self.catalog = catalog

    def read_project(
        self,
        s7p_path: Path,
        *,
        apply_env_replacement: bool = True,
        filter_deleted: bool = True,
    ) -> ProjectObjectModel:
        """Read a single `.s7p` project directory into a `ProjectObjectModel`."""
        s7p = s7p_path.resolve()
        proj_dir = s7p.parent
        hdr = parse_s7p_header(s7p)
        model = ProjectObjectModel(
            s7p_path=str(s7p),
            format_mode=hdr["format_mode"],
            discriminator=hdr["discriminator"],
            project_env=None,
        )
        for code in hdr["statuses"]:
            model.diagnostics.append(Diagnostic(code, s7p.name, hdr["format_mode"]))
        if hdr["format_mode"] != "RAW_LE_2200":
            model.incomplete_graph = True
            return model

        # 1) Root POM links & project-local Env
        pom_chain, pom_diags = read_pom_links(proj_dir, hdr["knil_offset"])
        model.pom_links = pom_chain.records
        model.diagnostics.extend(pom_diags)
        unit_ids = sorted(
            {e.unit_id for e in pom_chain.records if e.unit_type == ROOT_PROJECT_TYPE and e.unit_id > 0}
        )
        model.root_unit_ids = unit_ids
        if len(unit_ids) == 1:
            model.project_env = TagTOD(ROOT_PROJECT_TYPE, unit_ids[0])
        elif len(unit_ids) > 1:
            # Ambiguous multi-UnitID root without Windows registry (SPEC-02-07).
            model.project_env = None
            model.diagnostics.append(
                Diagnostic(
                    "UNRESOLVED",
                    "link.lnk",
                    f"Multiple saved root UnitIDs without registry: {unit_ids}",
                )
            )

        stations_in_root = {
            (e.obj_type, e.obj_id)
            for e in pom_chain.records
            if e.obj_type in V1_STATION_TYPES and e.rel_id == RELID_PROJECT_TO_STATION
        }

        # 2) CExtRefShelf XMLs
        xml_counts, xml_diags = read_extref_xmls(proj_dir)
        model.extref_xmls = xml_counts
        model.diagnostics.extend(xml_diags)

        # 3) RES 0x144101
        res_entries, res_del, res_col, res_diags = read_res_offline(
            proj_dir, filter_deleted=filter_deleted
        )
        model.res_entries = res_entries
        model.res_deleted_count = res_del
        model.res_deleted_offset_collisions = res_col
        model.diagnostics.extend(res_diags)

        # 4) S7B 0x116001
        s7b_folders, s7b_del, s7b_diags = read_s7b_folders(
            proj_dir, filter_deleted=filter_deleted
        )
        model.s7b_folders = s7b_folders
        model.s7b_deleted_count = s7b_del
        model.diagnostics.extend(s7b_diags)

        # 5) Hardware domains + HADDRES3 v21 + BGR + PAE/PAA
        hw = read_hardware_domains(
            proj_dir,
            self.catalog,
            model.project_env,
            stations_in_root,
            apply_env_replacement=apply_env_replacement,
            filter_deleted=filter_deleted,
        )
        model.hw_objects = hw["hw_objects"]
        model.hw_relations = hw["hw_relations"]
        model.hw_deleted_relations = hw["hw_deleted_relations"]
        model.io_addresses = hw["io_addresses"]
        model.io_overlaps = hw["io_overlaps"]
        model.bgr_blob_count = hw["bgr_blob_count"]
        model.bgr_entry_count = hw["bgr_entry_count"]
        model.bgr_malformed_count = hw["bgr_malformed_count"]
        model.bgr_by_owner = hw["bgr_by_owner"]
        model.process_images = hw["process_images"]
        model.raw_preserved = hw["raw_preserved"]
        model.diagnostics.extend(hw["diagnostics"])
        model.out_of_scope_domains = hw["out_of_scope_domains"]

        if filter_deleted:
            collect_shared_interfaces(proj_dir, model, stations_in_root)
        if any(d.code in _INCOMPLETE_TRIGGERS for d in model.diagnostics):
            model.incomplete_graph = True
        return model

    def get_linked_objects(
        self,
        model: ProjectObjectModel,
        owner_tod: TagTOD,
        rel_id: int = 0,
        target_type: int = 0,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """Dispatch linked-object queries matching `AUTGetLinkedObjects` (SPEC-02-12)."""
        if owner_tod.obj_type == 0:
            return [], ["REJECTED_NULL_DESC"]
        if owner_tod.obj_type in UNVERIFIED_S7HKCOMX_TYPES:
            return [], ["UNRESOLVED", "INCOMPLETE_GRAPH"]

        if owner_tod.obj_type == ROOT_PROJECT_TYPE:
            recs = filter_knil_records(model.pom_links, rel_id=rel_id, target_type=target_type)
            return [r.to_dict() for r in recs], []

        if owner_tod.obj_type == RES_OFFLINE_TYPE:
            for res in model.res_entries:
                if res.res_id == owner_tod.obj_id:
                    recs = filter_knil_records(res.links, rel_id=rel_id, target_type=target_type)
                    return [r.to_dict() for r in recs], []
            return [], []

        if owner_tod.obj_type == S7B_FOLDER_TYPE:
            for folder in model.s7b_folders:
                if folder.folder_id == owner_tod.obj_id:
                    recs = filter_knil_records(folder.links, rel_id=rel_id, target_type=target_type)
                    return [r.to_dict() for r in recs], []
            return [], []

        # Hardware objects via HRELATI1 direction lists
        group_filter = {-1: "parent", -2: "child", -3: "friend"}.get(rel_id)
        out: list[dict[str, Any]] = []
        statuses: list[str] = []
        for rel in model.hw_relations:
            if rel.src_type != owner_tod.obj_type or rel.src_id != owner_tod.obj_id:
                continue
            if rel.direction == "UNRESOLVED" and "INCOMPLETE_GRAPH" not in statuses:
                statuses.extend(["UNRESOLVED", "INCOMPLETE_GRAPH"])
            if group_filter is not None:
                if rel.direction != group_filter:
                    continue
            elif rel_id != 0 and rel.rel_id != rel_id:
                continue
            if target_type != 0 and rel.tgt_type != target_type:
                continue
            out.append(
                {
                    "obj_type": hex(rel.tgt_type),
                    "obj_id": rel.tgt_id,
                    "rel_id": hex(rel.rel_id),
                    "direction": rel.direction,
                }
            )
        return out, statuses
