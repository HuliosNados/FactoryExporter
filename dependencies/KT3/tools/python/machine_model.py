"""Conservative projection of canonical STEP7 exports into a scoped machine model."""
from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path
import json
import re

from pack_core import (VERSION, digest, stable, file_hash, read_csv, load_json,
                       export_dir, export_file, logical_path, validate_awl, parse_symbols, under,
                       safe_child)

META_FILES = ("BLOCK_METADATA.csv", "BLOCK_EXPORT_STATUS.csv", "STEP7_PROGRAM_INSTANCES.csv",
              "STEP7_HIERARCHY.json", "STEP7_IDENTITY_CONFLICTS.csv", "LEGACY_IDENTITY_BINDINGS.csv",
              "CROSS_CPU_LINKS.csv", "COMPONENT_ROLES.csv", "STEP7_COM_TARGET.json")


class MachineModel:
    def __init__(self, asset: str, rows: list[dict], factory: Path, assets: Path, aliases=None,
                 packs_root: Path | None = None, identity_context=None):
        self.asset, self.rows, self.factory, self.assets = asset, rows, factory.resolve(), assets.resolve()
        self.packs_root = (packs_root or (self.factory / "machine_packs")).resolve()
        self.aliases = sorted(set(aliases or []))
        self.identity_context = dict(identity_context or {})
        self.info = load_json(assets / asset / "ASSET_INFO.json", {})
        self.files, self.projects, self.components, self.programs = {}, [], {}, {}
        self.blocks, self.gaps, self.bindings, self.transfers = [], [], [], []
        self.migration_provenance = []
        self._program_lookup = {}
        self._project_keys = set()
        self._collision_paths = set()
        self._plc_inventories = []
        self.layer_records = []
        self.layer_inventories = {}
        for row in sorted(rows, key=lambda r: r.get("ProjectKey", "")):
            self._project(row)
        self._check_collisions()
        from layer_evidence import collect_layers
        collect_layers(self)
        runtime_dependencies = self._runtime_revision_dependencies()
        # Actual file bytes are authoritative; state timestamps/status cannot mask changes.
        # Engineering revision identity excludes display metadata/aliases. Canonical names can
        # change without manufacturing a new engineering revision. Physical ownership is included,
        # but whole-file registry/binding provenance hashes are manifest evidence only so a change
        # to another asset does not invalidate every Machine Pack.
        seed = {"asset_id": asset, "builder": VERSION,
                "projects": [{k: p.get(k) for k in ("project_key", "project_type", "present", "content_id")}
                             for p in self.projects],
                "inputs": sorted((key, f["sha256"]) for key, f in self.files.items()),
                "gaps": self.gaps, "layer_inventories": self.layer_inventories}
        if self.identity_context:
            revision_identity = {k: v for k, v in self.identity_context.items()
                                 if k not in ("display_name", "provenance")}
            seed["physical_identity"] = revision_identity
        if runtime_dependencies:
            # Runtime graph binding depends on the referenced immutable index being present.
            # Include that external fact so a later-arriving historical revision cannot reuse
            # an earlier unbound pack with the same normalized input files.
            seed["runtime_revision_dependencies"] = runtime_dependencies
        self.input_digest = digest(json.dumps(seed, ensure_ascii=False, sort_keys=True).encode("utf-8"))
        self.revision = "rev_" + self.input_digest[:24]
        for block in self.blocks:
            block.update(asset_id=asset, revision_id=self.revision)
            block["evidence_id"] = stable("evidence", asset, self.revision, block["block_instance_id"], block["source_sha256"])
        self.coverage = self._coverage()

    def _runtime_revision_dependencies(self):
        dependencies = []
        revisions = self.packs_root / self.asset / "revisions"
        for record in self.layer_records:
            if record.get("layer") != "runtime" or record.get("problems"):
                continue
            revision_id = str(record.get("payload", {}).get("engineering_revision_id", ""))
            dependency = {"entity_id": record.get("entity_id", ""),
                          "engineering_revision_id": revision_id,
                          "index_state": "MISSING"}
            try:
                index = safe_child(revisions, revision_id) / "index.sqlite"
                if index.is_file():
                    dependency["index_state"] = "PRESENT"
                    dependency["index_sha256"] = file_hash(index)
            except (ValueError, OSError):
                dependency["index_state"] = "INVALID"
            dependencies.append(dependency)
        return sorted(dependencies, key=lambda item: (item["entity_id"], item["engineering_revision_id"]))

    def gap(self, code: str, project="", entity="", details="", severity="WARN"):
        self.gaps.append(dict(code=code, severity=severity, project_key=project, entity_id=entity, details=details))

    def add_file(self, project: str, root: Path, path: Path) -> str:
        rel = path.resolve().relative_to(root.resolve()).as_posix()
        key = project + "/" + rel
        if key not in self.files:
            self.files[key] = dict(project_key=project, relative_path=rel, sha256=file_hash(path),
                                   bytes=path.stat().st_size, _path=str(path),
                                   original_locator=path.resolve().relative_to(self.factory).as_posix()
                                   if under(path, self.factory) else str(path))
        return key

    def _project(self, row):
        key, kind = row.get("ProjectKey", ""), row.get("ProjectType", "")
        if not key or key in self._project_keys:
            raise ValueError("DUPLICATE_OR_EMPTY_PROJECT_KEY: " + key)
        self._project_keys.add(key)
        root = export_dir(row, self.factory, self.assets)
        self.projects.append(dict(project_key=key, project_type=kind, present=bool(root),
                                  project_path=row.get("ProjectPath", ""), content_id=row.get("ContentId", ""),
                                  source_status=row.get("LastStatus", ""),
                                  algorithm_revision=row.get("AlgorithmRevision", "")))
        if root is None:
            if kind == "STEP7_CLASSIC":
                self._plc_inventories.append(False)
            self.gap("ACTIVE_EXPORT_MISSING", key, details=row.get("LastExportPath", ""), severity="ERROR")
            return
        for name in META_FILES:
            p = root / name
            if p.is_file():
                self.add_file(key, root, p)
        if kind != "STEP7_CLASSIC":
            self.gap("LAYER_ADAPTER_NOT_IMPLEMENTED", key, details=kind)
            return
        self._migration_provenance(key, root, row)
        # Snapshot only relevant static evidence, never runtime or unrelated generations.
        source = root / "source"
        for p in sorted(source.rglob("*")) if source.is_dir() else []:
            if p.is_file() and p.suffix.lower() in (".awl", ".scl", ".asc", ".cfg", ".xml", ".json"):
                self.add_file(key, root, p)
        metadata = read_csv(root / "BLOCK_METADATA.csv")
        statuses = read_csv(root / "BLOCK_EXPORT_STATUS.csv")
        captured = read_csv(root / "STEP7_PROGRAM_INSTANCES.csv")
        hierarchy = load_json(root / "STEP7_HIERARCHY.json", {})
        inventory_complete = (hierarchy.get("Complete") is True and hierarchy.get("BlockInventoryComplete") is True
                              and hierarchy.get("ExpectedUserBlocks") == len(metadata)
                              and len(hierarchy.get("Programs", [])) == len(captured))
        self._plc_inventories.append(inventory_complete)
        if not inventory_complete:
            self.gap("INVENTORY_COMPLETENESS_UNPROVEN", key, details="Coverage denominator is the available metadata inventory only.")
        if not metadata and not inventory_complete:
            self.gap("STEP7_BLOCK_METADATA_MISSING", key, severity="ERROR")
        by_pi, by_path, by_name = defaultdict(list), defaultdict(list), defaultdict(list)
        for p in captured:
            by_pi[p.get("ProgramInstanceId", "")].append(p)
            by_path[logical_path(p.get("ProgramLogPath", ""))].append(p)
            by_name[p.get("ProgramName", "")].append(p)
        status_map = defaultdict(list)
        for s in statuses:
            status_map[(s.get("ControllerId", ""), s.get("ProgramInstanceId") or logical_path(s.get("ProgramLogPath", "")) or s.get("Program", ""), re.sub(r"\s+", "", s.get("Block", "")).upper())].append(s)
        legacy_counts = Counter((r.get("Program", ""), re.sub(r"\s+", "", r.get("Block", "")).upper()) for r in metadata)
        # Empty programs must survive, and symbols must not depend on an exported block.
        for p in captured:
            self._program(key, root, p, p.get("ProgramName", ""))
        maps = read_csv(root / "LEGACY_IDENTITY_BINDINGS.csv")
        maps_by_row = defaultdict(list)
        for mapping in maps:
            maps_by_row[mapping.get("MetadataRow", "")].append(mapping)
        for ordinal, m in enumerate(metadata, 1):
            block = re.sub(r"\s+", "", m.get("Block", "")).upper()
            name, raw_pi, path = m.get("Program", ""), m.get("ProgramInstanceId", ""), m.get("ProgramLogPath", "")
            join_key = (m.get("ControllerId", ""), raw_pi or logical_path(path) or name, block)
            candidates = status_map[join_key]
            s = candidates[0] if len(candidates) == 1 else {}
            entries = by_pi.get(raw_pi, []) if raw_pi else by_path.get(logical_path(path), []) if path else []
            owner_conflict = bool(entries and m.get("ControllerId") and not any(p.get("ControllerId") == m["ControllerId"] for p in entries))
            if m.get("ControllerId"):
                entries = [p for p in entries if p.get("ControllerId") == m["ControllerId"]]
            if len(entries) > 1 and path:
                entries = [p for p in entries if logical_path(p.get("ProgramLogPath", "")) == logical_path(path)
                           and (not m.get("ControllerId") or m["ControllerId"] == p.get("ControllerId"))]
            captured_p = entries[0] if len(entries) == 1 else {}
            recovered, mapped_source = self._binding(key, root, m, ordinal, maps_by_row.get(str(ordinal), []))
            if recovered:
                captured_p = recovered
            if not captured_p and raw_pi:
                # Preserve source-supplied ID, but do not manufacture a CPU without owner evidence.
                captured_p = dict(m, ProgramName=name)
            physical_hints = {logical_path(r.get("File", "")) for r in candidates if r.get("File")}
            unanimous_source = None
            if len(physical_hints) == 1 and all(r.get("File") for r in candidates):
                unanimous_source = export_file(root, candidates[0]["File"])
            if not captured_p and unanimous_source and unanimous_source.parent.name.casefold() == "blocks":
                physical_folder = unanimous_source.parent.parent
                captured_p = dict(SourceDirectory=str(physical_folder),
                                  SymbolFile=str(physical_folder / "SYMBOL_TABLE.asc"),
                                  PhysicalProgramScope=physical_folder.relative_to(root).as_posix(),
                                  IdentityQuality="LEGACY_PHYSICAL_SOURCE_SCOPE")
            program = self._program(key, root, captured_p, name)
            pid, cid = program["program_instance_id"], program["component_id"]
            ambiguous = program["identity_status"] != "PROVEN"
            if not recovered and m.get("ControllerId") and (owner_conflict or m["ControllerId"] != captured_p.get("ControllerId")):
                ambiguous = True
                self.gap("METADATA_CONTROLLER_CONFLICT", key, pid, m["ControllerId"], "ERROR")
            collision = not raw_pi and not path and legacy_counts[(name, block)] > 1 and not recovered
            if collision or len(entries) > 1:
                ambiguous = True
            key_args = (self.asset, key, cid, pid, block)
            bid = stable("block", *key_args)
            if collision or len(entries) > 1:
                bid = stable("unresolved_block", *key_args, ordinal)
            source_path = mapped_source or unanimous_source
            if source_path is None and s.get("File"):
                source_path = export_file(root, s["File"])
            if source_path is None and program.get("source_directory"):
                source_path = export_file(root, program["source_directory"].rstrip("/\\") + "/blocks/" + block + ".awl")
            if source_path and program.get("source_directory") and not recovered:
                expected_source = export_file(root, program["source_directory"].rstrip("/\\") + "/blocks/" + block + ".awl")
                if expected_source is None or source_path.resolve() != expected_source.resolve():
                    ambiguous = True
                    self.gap("SOURCE_OWNER_PATH_MISMATCH", key, pid, str(source_path), "ERROR")
            if source_path is None and not raw_pi:
                # Exact legacy folder only. No global search by block number.
                source_path = export_file(root, "source/" + name + "/blocks/" + block + ".awl")
            symbol_values = defaultdict(set)
            for symbol in program.get("_symbols", []):
                symbol_values[symbol["symbol"]].add(symbol["address_norm"])
            symbol_map = {k: next(iter(v)) for k, v in symbol_values.items() if len(v) == 1}
            valid = validate_awl(source_path, block, symbol_map) if source_path else {"ok": False, "status": "MISSING"}
            source_key = self.add_file(key, root, source_path) if source_path else ""
            status = s.get("Status", "")
            protected = (m.get("KnowHowProtection", "").lower() == "true" or
                         m.get("IsEncrypted", "").lower() == "true" or m.get("Language", "").upper().startswith("F-") or status == "PROTECTED")
            source_state = ("PROTECTED" if protected else "SOURCE_VALID" if valid["ok"] else
                            "MANUAL_REQUIRED" if status.startswith("MANUAL_REQUIRED") else "TECHNICAL_UNRESOLVED")
            classification = {"SOURCE_VALID": "SOURCE", "TECHNICAL_UNRESOLVED": "UNRESOLVED"}.get(source_state, source_state)
            intended = (str(source_path.resolve()) if source_path else
                        str(root / (program.get("source_directory") or ("source/" + name)) / "blocks" / (block + ".awl")))
            collision_path = (key, logical_path(intended))
            if collision:
                self._collision_paths.add(collision_path)
            record = dict(project_key=key, component_id=cid, station_id=program["station_id"], cpu_id=program["cpu_id"],
                          program_instance_id=pid, program_name=name, block_instance_id=bid, entity_id=bid,
                          block=block, block_type=re.sub(r"\d+$", "", block),
                          block_number=int(re.search(r"\d+$", block).group()) if re.search(r"\d+$", block) else None,
                          language=m.get("Language", ""), size=m.get("Size", ""), comment=m.get("Comment", ""),
                          status=status, classification=classification, source_state=source_state,
                          identity_state="AMBIGUOUS" if ambiguous else "PROVEN",
                          identity_status="AMBIGUOUS" if ambiguous else "PROVEN", physical_status=valid["status"],
                          physical_reliable="True" if source_state == "SOURCE_VALID" and not ambiguous else "False",
                          _collision_path=collision_path,
                          physical_valid=bool(valid["ok"]), source_key=source_key,
                          source_locator=self.files[source_key]["original_locator"] if source_key else "",
                          source_sha256=self.files[source_key]["sha256"] if source_key else "",
                          metadata_locator=key + "/BLOCK_METADATA.csv", metadata_row=ordinal,
                          ownership_provenance=program["provenance"], _source_path=str(source_path) if source_path else "")
            self.blocks.append(record)
            if ambiguous:
                self.gap("LEGACY_CONTROLLER_AMBIGUOUS" if not captured else "CONTROLLER_IDENTITY_AMBIGUOUS",
                         key, bid, "No unique, evidenced controller/program owner; row retained without guessing.")
            if len(candidates) > 1:
                self.gap("STATUS_ROW_AMBIGUOUS", key, bid, "Status rows were not paired by occurrence.")
            if collision:
                self.gap("LEGACY_PATH_COLLISION", key, bid, name + "/" + block, "ERROR")
        self._roles(key, root)
        for t in read_csv(root / "CROSS_CPU_LINKS.csv"):
            proof = export_file(root, t.get("EvidenceFile", ""))
            if proof:
                self.add_file(key, root, proof)
            self.transfers.append(dict(t, _project_key=key, _root=str(root)))

    def _migration_provenance(self, project, root, state):
        """Validate and index provenance already committed by LegacyMigration.

        This consumes the canonical migrated workspace only. It never reopens the
        legacy export and never infers an owner from names or block membership.
        """
        marker_path = root / "STEP7_MIGRATION_COMPLETE.json"
        report_path = root / "MIGRATION_REPORT.json"
        bindings_path = root / "legacy_inputs/LEGACY_PROGRAM_BINDINGS.csv"
        declared = (state.get("LastStatus") == "OFFLINE_MIGRATED" or marker_path.is_file()
                    or report_path.is_file())
        if not declared:
            return
        record = dict(project_key=project, status="INVALID", files=[], bindings=[])
        self.migration_provenance.append(record)
        problems = []

        def present(path, role, target):
            if not path.is_file():
                problems.append("MISSING_" + role.upper())
                return None
            for existing in record["files"]:
                if existing["_path"] == str(path) and existing["target"] == target:
                    return existing
            source_key = self.add_file(project, root, path)
            item = dict(role=role, source_key=source_key, sha256=self.files[source_key]["sha256"],
                        target=target, _path=str(path))
            record["files"].append(item)
            return item

        marker_file = present(marker_path, "migration_marker", "STEP7_MIGRATION_COMPLETE.json")
        report_file = present(report_path, "migration_report", "MIGRATION_REPORT.json")
        marker = load_json(marker_path, {}) if marker_file else {}
        report = load_json(report_path, {}) if report_file else {}
        if marker_file and not isinstance(marker, dict):
            problems.append("MARKER_NOT_OBJECT")
            marker = {}
        if report_file and not isinstance(report, dict):
            problems.append("REPORT_NOT_OBJECT")
            report = {}
        if marker.get("Mode") != "OFFLINE_LEGACY_MIGRATION" or marker.get("Completed") is not True:
            problems.append("MARKER_NOT_COMPLETED_MIGRATION")
        if report.get("mode") != "OFFLINE_LEGACY_MIGRATION":
            problems.append("REPORT_MODE_INVALID")
        if marker.get("RunId") != report.get("run_id"):
            problems.append("RUN_ID_MISMATCH")
        if logical_path(marker.get("ProjectPath", "")) != logical_path(report.get("project_path", "")):
            problems.append("PROJECT_PATH_MISMATCH")

        declared_hashes = marker.get("InputHashes", {})
        if not isinstance(declared_hashes, dict):
            problems.append("MARKER_INPUT_HASHES_INVALID")
            declared_hashes = {}
        for locator, expected in sorted(declared_hashes.items()):
            try:
                source = safe_child(root, locator)
                if not source.is_file():
                    problems.append("DECLARED_FILE_MISSING:" + locator)
                elif file_hash(source) != expected:
                    problems.append("DECLARED_HASH_MISMATCH:" + locator)
            except (ValueError, OSError, TypeError):
                problems.append("DECLARED_FILE_INVALID:" + str(locator))
        if report_file and declared_hashes.get("MIGRATION_REPORT.json") != report_file["sha256"]:
            problems.append("REPORT_HASH_NOT_DECLARED")

        gates = report.get("program_bindings", {})
        if not isinstance(gates, dict):
            problems.append("REPORT_PROGRAM_BINDINGS_INVALID")
            gates = {}
        accepted = {name: gate for name, gate in gates.items()
                    if isinstance(gate, dict) and gate.get("valid") is True
                    and gate.get("mapping_basis") == "REVIEWED_PROGRAM_BINDING"}
        binding_rows = read_csv(bindings_path) if bindings_path.is_file() else []
        bindings_file = None
        if accepted or bindings_path.is_file():
            bindings_file = present(bindings_path, "legacy_program_bindings", "LEGACY_PROGRAM_BINDINGS.csv")
            if bindings_file and declared_hashes.get("legacy_inputs/LEGACY_PROGRAM_BINDINGS.csv") != bindings_file["sha256"]:
                problems.append("PROGRAM_BINDINGS_HASH_NOT_DECLARED")
        if accepted and not bindings_file:
            problems.append("PROGRAM_BINDINGS_MISSING")

        rows_by_program = defaultdict(list)
        for binding in binding_rows:
            rows_by_program[binding.get("LegacyProgram", "")].append(binding)
        provenance = report.get("provenance", [])
        if not isinstance(provenance, list):
            problems.append("REPORT_PROVENANCE_INVALID")
            provenance = []
        for name, gate in sorted(accepted.items()):
            candidates = rows_by_program.get(name, [])
            if len(candidates) != 1:
                problems.append("PROGRAM_BINDING_ROW_COUNT:" + name)
                continue
            binding = candidates[0]
            evidence_sha = binding.get("EvidenceSha256", "")
            proof_path = root / "legacy_inputs" / "proofs" / evidence_sha
            proof_name = re.split(r"[\\\\/]", binding.get("EvidenceFile", ""))[-1] or "review_evidence"
            proof_name = re.sub(r"[^A-Za-z0-9._-]", "_", proof_name).strip(".") or "review_evidence"
            # Keep the revision path below the legacy MAX_PATH boundary. The full
            # SHA remains in the binding row and provenance index.
            proof_target = "proofs/" + evidence_sha[:16] + "_" + proof_name
            proof_file = present(proof_path, "review_evidence", proof_target)
            expected = {
                "LegacyProjectPath": report.get("project_path", ""),
                "MetadataSha256": report.get("metadata_sha256", ""),
                "ControllerId": gate.get("controller_id", ""),
                "ProgramInstanceId": gate.get("program_instance_id", ""),
                "MappingBasis": gate.get("mapping_basis", ""),
                "EvidenceSha256": gate.get("evidence_sha256", ""),
            }
            for field, value in expected.items():
                actual = binding.get(field, "")
                equal = logical_path(actual) == logical_path(value) if field == "LegacyProjectPath" else actual == value
                if not equal:
                    problems.append("PROGRAM_BINDING_FIELD_MISMATCH:" + name + ":" + field)
            proof_locator = "legacy_inputs/proofs/" + evidence_sha
            if not proof_file or proof_file["sha256"] != evidence_sha:
                problems.append("REVIEW_EVIDENCE_HASH_MISMATCH:" + name)
            if declared_hashes.get(proof_locator) != evidence_sha:
                problems.append("REVIEW_EVIDENCE_NOT_DECLARED:" + name)
            matching_decisions = [item for item in provenance if isinstance(item, dict)
                and item.get("controller_id") == gate.get("controller_id")
                and item.get("program_instance_id") == gate.get("program_instance_id")
                and item.get("mapping_basis") == "REVIEWED_PROGRAM_BINDING"
                and item.get("binding_evidence_sha256") == evidence_sha]
            if not matching_decisions:
                problems.append("PROGRAM_BINDING_DECISIONS_MISSING:" + name)
            record["bindings"].append(dict(
                project_key=project, LegacyProjectPath=binding.get("LegacyProjectPath", ""),
                LegacyProgram=name, ControllerId=binding.get("ControllerId", ""),
                ProgramInstanceId=binding.get("ProgramInstanceId", ""),
                MappingBasis=binding.get("MappingBasis", ""),
                EvidenceFile="validation/provenance/" + project + "/" + proof_target,
                EvidenceSha256=evidence_sha, MetadataSha256=binding.get("MetadataSha256", ""),
                MigrationRunId=report.get("run_id", ""), IdentityRunId=report.get("identity_run_id", ""),
                ReportSha256=report_file["sha256"] if report_file else "",
                LegacyProgramBindingsSha256=bindings_file["sha256"] if bindings_file else "",
                LegacyCount=gate.get("legacy_count", ""), CurrentCount=gate.get("current_count", ""),
                BindingStatus="ACCEPTED_CANONICAL_MIGRATION_PROVENANCE"))
        extra = sorted(set(rows_by_program) - set(accepted))
        if extra:
            problems.append("UNACCEPTED_PROGRAM_BINDINGS:" + ",".join(extra))
        record.update(migration_run_id=report.get("run_id", ""),
                      identity_run_id=report.get("identity_run_id", ""), problems=sorted(set(problems)))
        if problems:
            record["bindings"] = []
            self.gap("MIGRATION_PROVENANCE_INVALID", project,
                     details="; ".join(sorted(set(problems))), severity="ERROR")
        else:
            record["status"] = "VALID"
            self.bindings.extend(record["bindings"])

    def _program(self, project, root, p, name):
        raw_id = p.get("ProgramInstanceId", "") or logical_path(p.get("ProgramLogPath", ""))
        raw_controller = p.get("ControllerId", "")
        quality = p.get("IdentityQuality", "")
        module_evidence = p.get("ModuleLogPath", "")
        program_evidence = p.get("ProgramLogPath") or p.get("ProgramGuid") or p.get("ProgramIdentityKey") or quality == "VERIFIED_LEGACY_BINDING"
        proven = bool(raw_id and program_evidence and raw_controller and
                      (module_evidence or (p.get("ModulePresent", "").lower() == "true" and p.get("CpuIdentityKey"))
                       or quality == "VERIFIED_LEGACY_BINDING"))
        if raw_controller.startswith("plc_unassigned_"):
            proven = False
        cpu_key = p.get("CpuIdentityKey") or ("path:" + module_evidence if module_evidence else "") or (raw_controller if proven else "")
        canonical_program_key = ("guid:" + p["ProgramGuid"] if p.get("ProgramGuid") else
                                 "path:" + logical_path(p["ProgramLogPath"]) if p.get("ProgramLogPath") else
                                 p.get("ProgramIdentityKey") or raw_id or p.get("PhysicalProgramScope") or name)
        cid = stable("plc" if proven else "unresolved", self.asset, project, logical_path(cpu_key) if proven else canonical_program_key)
        pid = stable("program", self.asset, project, cid, canonical_program_key)
        lookup_key = (project, raw_controller, raw_id)
        if lookup_key in self._program_lookup and self._program_lookup[lookup_key] != pid:
            if self._program_lookup[lookup_key] is not None:
                self.gap("SOURCE_PROGRAM_ID_CONFLICT", project, details=str(lookup_key), severity="ERROR")
            self._program_lookup[lookup_key] = None
        else:
            self._program_lookup[lookup_key] = pid
        if pid in self.programs:
            return self.programs[pid]
        station_key = p.get("StationIdentityKey") or p.get("StationLogPath", "")
        sid = stable("station", self.asset, project, logical_path(station_key)) if station_key else ""
        cpu_id = stable("cpu", self.asset, project, logical_path(cpu_key)) if proven else ""
        provenance = p.get("Provenance") or project + "/STEP7_PROGRAM_INSTANCES.csv"
        self.components.setdefault(cid, dict(component_id=cid, kind="plc_controller" if proven else "plc_scope_unresolved",
                                              project_key=project, source_controller_id=raw_controller,
                                              display_name=p.get("ControllerDisplay") or p.get("ModuleName") or "Unknown PLC owner",
                                              station_id=sid, station_name=p.get("StationName", ""),
                                              station_identity_raw=station_key, cpu_id=cpu_id,
                                              cpu_name=p.get("ModuleName", ""), cpu_identity_raw=cpu_key,
                                              order_number=p.get("OrderNumber", ""), role="", identity_quality=quality or "UNKNOWN",
                                              identity_status="PROVEN" if proven else "AMBIGUOUS", provenance=provenance))
        sym_path = export_file(root, p.get("SymbolFile", ""))
        source_directory = p.get("SourceDirectory", "")
        # Exact legacy program folder scopes symbols to a physical source set, not to a CPU.
        if not source_directory and not raw_id and name:
            source_directory = "source/" + name
        if sym_path is None and source_directory:
            sym_path = export_file(root, source_directory.rstrip("/\\") + "/SYMBOL_TABLE.asc")
        sym_key = self.add_file(project, root, sym_path) if sym_path else ""
        symbols = parse_symbols(sym_path) if sym_path else []
        if sym_path and sym_path.stat().st_size and not symbols:
            self.gap("SYMBOL_FORMAT_UNSUPPORTED_OR_EMPTY", project, pid, sym_key)
        program = dict(program_instance_id=pid, component_id=cid, project_key=project, source_program_id=raw_id,
                       program_name=p.get("ProgramName") or name, program_log_path=p.get("ProgramLogPath", ""),
                       source_program_index=p.get("ProgramIndex", ""), identity_status="PROVEN" if proven else "AMBIGUOUS",
                       station_id=sid, cpu_id=cpu_id, identity_quality=quality, provenance=provenance,
                       source_directory=source_directory, symbol_source_key=sym_key, _symbols=symbols)
        self.programs[pid] = program
        if proven and not sid:
            self.gap("STATION_METADATA_MISSING", project, cid, "CPU ownership is known; station metadata is not.")
        return program

    def _roles(self, project, root):
        grouped = defaultdict(list)
        for row in read_csv(root / "COMPONENT_ROLES.csv"):
            proof = export_file(root, row.get("EvidenceFile", ""))
            proof_key = self.add_file(project, root, proof) if proof else ""
            pid = self._program_lookup.get((project, row.get("ControllerId", ""), row.get("ProgramInstanceId", "")))
            if not (pid and proof and row.get("Role", "").strip() and
                    file_hash(proof) == row.get("EvidenceSha256") and
                    self.programs[pid]["identity_status"] == "PROVEN"):
                self.gap("COMPONENT_ROLE_UNPROVEN", project, details=str(row))
                continue
            grouped[self.programs[pid]["component_id"]].append((row, proof_key))
        for cid, entries in grouped.items():
            roles = {r["Role"].strip() for r, _ in entries}
            if len(roles) != 1:
                self.gap("COMPONENT_ROLE_CONFLICT", project, cid, str(sorted(roles)), "ERROR")
                continue
            self.components[cid].update(role=next(iter(roles)),
                role_aliases=sorted({a.strip() for r, _ in entries for a in r.get("Aliases", "").split("|") if a.strip()}),
                role_evidence=sorted({key for _, key in entries}))

    def _binding(self, key, root, row, ordinal, candidates):
        if not candidates:
            return {}, None
        if len(candidates) != 1:
            self.gap("LEGACY_BINDING_CONFLICT", key, details=str(ordinal), severity="ERROR")
            return {}, None
        b = candidates[0]
        source, proof = export_file(root, b.get("SourceFile", "")), export_file(root, b.get("EvidenceFile", ""))
        meta = self.files.get(key + "/BLOCK_METADATA.csv", {})
        ok = (b.get("MetadataSha256") == meta.get("sha256") and b.get("Block") == row.get("Block") and
              b.get("ProgramInstanceId") and b.get("ControllerId") and source and proof and
              file_hash(source) == b.get("SourceSha256") and file_hash(proof) == b.get("EvidenceSha256"))
        if not ok:
            self.gap("LEGACY_BINDING_UNPROVEN", key, details=str(ordinal), severity="ERROR")
            return {}, None
        proof_key = self.add_file(key, root, proof)
        self.bindings.append(dict(metadata_row=ordinal, project_key=key, evidence=proof_key, method="EXPLICIT_PROVENANCE_BINDING"))
        return dict(b, IdentityQuality="VERIFIED_LEGACY_BINDING", Provenance=proof_key, ProgramName=row.get("Program", "")), source

    def _check_collisions(self):
        ids = Counter(b["block_instance_id"] for b in self.blocks)
        owners = defaultdict(set)
        for b in self.blocks:
            if b["_source_path"]:
                owners[str(Path(b["_source_path"]).resolve()).casefold()].add(b["block_instance_id"])
        for i, b in enumerate(self.blocks, 1):
            duplicate = ids[b["block_instance_id"]] > 1
            shared = bool(b["_source_path"] and len(owners[str(Path(b["_source_path"]).resolve()).casefold()]) > 1)
            if duplicate or shared:
                self.gap("DUPLICATE_BLOCK_ID" if duplicate else "SOURCE_PATH_COLLISION", b["project_key"], b["block_instance_id"], b["source_locator"], "ERROR")
                b.update(identity_status="AMBIGUOUS", identity_state="AMBIGUOUS", physical_reliable="False")
                self._collision_paths.add(b["_collision_path"])
                if duplicate:
                    b["block_instance_id"] = stable("unresolved_block", b["block_instance_id"], i)
                    b["entity_id"] = b["block_instance_id"]

    def _coverage(self):
        counts = Counter(b["source_state"] for b in self.blocks)
        total = len(self.blocks)
        pct = lambda v: round(100 * v / total, 2) if total else None
        # Physical paths, not hash deduplication: identical files on two proven CPUs remain two sources.
        physical = {b["_collision_path"] for b in self.blocks if b["source_state"] == "SOURCE_VALID"}
        reliable = sum(b["physical_reliable"] == "True" for b in self.blocks)
        proven = sum(b["identity_state"] == "PROVEN" for b in self.blocks)
        plc_complete = bool(self._plc_inventories) and all(self._plc_inventories)
        layers = {"plc": plc_complete, **{layer: self.layer_inventories.get(layer, {}).get("complete", False)
                  for layer in ("hmi", "electrical", "drive", "runtime")}}
        return dict(expected_block_instances=total, physical_source_valid=len(physical),
                    source_valid_instances=counts["SOURCE_VALID"], source_reliable=reliable,
                    protected=counts["PROTECTED"], manual_required=counts["MANUAL_REQUIRED"],
                    technical_unresolved=counts["TECHNICAL_UNRESOLVED"], identity_ambiguous=total-proven,
                    identity_proven=proven, source_state_counts=dict(counts),
                    identity_state_counts={"PROVEN": proven, "AMBIGUOUS": total-proven},
                    source_coverage_percent=pct(len(physical)),
                    classified_coverage_percent=pct(len(physical) + counts["PROTECTED"] + counts["MANUAL_REQUIRED"]),
                    machine_searchable_coverage_percent=pct(reliable),
                    controllers_detected=sum(c["kind"] == "plc_controller" for c in self.components.values()),
                    unresolved_scopes=sum(c["kind"] == "plc_scope_unresolved" for c in self.components.values()),
                    programs_per_plc=dict(Counter(p["component_id"] for p in self.programs.values())),
                    path_collisions=len(self._collision_paths),
                    collision_paths=[{"project_key": k, "path": p} for k,p in sorted(self._collision_paths)],
                    plc_inventory_complete=plc_complete, hmi_inventory_complete=layers["hmi"],
                    electrical_inventory_complete=layers["electrical"], drive_inventory_complete=layers["drive"],
                    runtime_inventory_complete=layers["runtime"], machine_pack_complete=all(layers.values()),
                    layer_completeness=layers,
                    inventory_complete=plc_complete,  # compatibility alias: PLC inventory only
                    full_step7_exports=0)
