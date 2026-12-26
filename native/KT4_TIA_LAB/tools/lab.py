#!/usr/bin/env python3
"""Field entry point. inventory never opens TIA; canary is capped at six."""
import argparse
import json
import os
import platform
import subprocess
import sys
import time
import uuid
from pathlib import Path
from resource_guard import admission, validate_limits

from core import (LAB_VERSION, WORKSPACE, PROJECTS, TAXONOMY, CANARY_CASES, binding_for, compatibility,
                  csv_rows, field_guard, inside, inventory, load_identity, log, logical_path,
                  execution_lock,
                  make_plan, normalize_worker, output_guard, read_json, sha256, stage_source,
                  utc, verify_source, version_tuple, write_json)

LAB = Path(__file__).resolve().parent.parent


def new_run(prefix):
    p = output_guard(LAB / "runs" / (prefix + "_" + time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:8]), LAB)
    p.mkdir(parents=True, exist_ok=False)
    return p


def check_config(config):
    validate_limits(config)
    if logical_path(config["workspace_root"]) != logical_path(WORKSPACE) or logical_path(config["projects_root"]) != logical_path(PROJECTS):
        raise ValueError("WORKSPACE_AND_SOURCE_ROOTS_ARE_FIXED")
    if config.get("production_integration") is not False or config.get("opener_policy") != "EXACT_PORTAL_ONLY_NO_UPGRADE":
        raise ValueError("LAB_SCOPE_POLICY_VIOLATION")
    if config.get("copy_project_open_mode", "SECONDARY") not in ("SECONDARY", "PRIMARY"):
        raise ValueError("INVALID_COPY_PROJECT_OPEN_MODE")
    scope, topic = config.get("native_traversal_scope", "FULL"), config.get("software_export_topic", "ALL")
    if scope not in ("FULL", "SOFTWARE"):
        raise ValueError("INVALID_TRAVERSAL_SCOPE")
    if topic not in ("ALL", "HMI_TAGS", "HMI_SCREENS", "HMI_CONNECTIONS", "HMI_ALARMS", "HMI_TEXT_LISTS", "HMI_SCRIPTS", "HMI_RECIPES", "PLC_BLOCKS", "PLC_TAGS"):
        raise ValueError("INVALID_SOFTWARE_TOPIC")
    if scope == "FULL" and topic != "ALL":
        raise ValueError("SOFTWARE_TOPIC_REQUIRES_SOFTWARE_SCOPE")
    defer_tables = config.get("defer_plc_tag_tables", False)
    if type(defer_tables) is not bool or (defer_tables and (scope != "SOFTWARE" or topic != "PLC_TAGS")):
        raise ValueError("INVALID_PLC_TABLE_DEFERRAL")
    navigator_limit = config.get("max_objects_per_navigator", 100000)
    if type(navigator_limit) is not int or not 1 <= navigator_limit <= 100000:
        raise ValueError("INVALID_NAVIGATOR_OBJECT_LIMIT")
    tag_start = config.get("tag_batch_start_index", 0)
    if type(tag_start) is not int or not 0 <= tag_start <= 100000:
        raise ValueError("INVALID_TAG_BATCH_START_INDEX")
    if tag_start and (scope != "SOFTWARE" or topic not in ("PLC_TAGS", "HMI_TAGS") or
                      (topic == "PLC_TAGS" and not defer_tables)):
        raise ValueError("TAG_BATCH_START_REQUIRES_INDIVIDUAL_TAG_BATCH")
    for name in ("worker_total_timeout_seconds", "worker_operation_timeout_seconds", "worker_open_timeout_seconds", "cleanup_timeout_seconds"):
        if not isinstance(config[name], int) or not 1 <= config[name] <= 7200:
            raise ValueError("INVALID_TIMEOUT:" + name)
    if not 1 <= config["max_canaries"] <= 6:
        raise ValueError("CANARY_CAP_CANNOT_EXCEED_SIX")


def windows_powershell_env():
    # Codex may inherit PowerShell 7 module paths. Let Windows PowerShell build its own defaults.
    return {key: value for key, value in os.environ.items() if key.casefold() != "psmodulepath"}


def powershell(script, arguments, log_path, timeout=180):
    exe = str(Path(os.environ["WINDIR"]) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")
    with Path(log_path).open("w", encoding="utf-8") as f:
        p = subprocess.run([exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)] + arguments,
                           stdout=f, stderr=subprocess.STDOUT, timeout=timeout, env=windows_powershell_env())
    if p.returncode:
        raise RuntimeError("POWERSHELL_SCRIPT_FAILED:" + str(p.returncode) + ":" + str(log_path))


def cmd_inventory(args, config):
    root = Path(config["projects_root"])
    field_guard(LAB, root)
    run = new_run("inventory")
    write_json(run / "RUN_CONTEXT.json", dict(lab_version=LAB_VERSION, execution_kind="WINDOWS_FIELD",
                host=platform.node(), python=sys.version, source_root=str(root), run_directory=str(run),
                created_utc=utc(), source_writes=0, projects_opened=0))
    print("Probe: registry and filesystem only. No TIA projects opened.\n" + str(run), flush=True)
    powershell(LAB / "scripts" / "Probe-Environment.ps1", ["-OutFile", str(run / "TIA_ENVIRONMENT.json")], run / "environment_probe.log")
    identity_dir = args.identity_dir or config.get("identity_input_directory")
    if identity_dir and not inside(identity_dir, Path(WORKSPACE)):
        raise ValueError("IDENTITY_INPUT_MUST_BE_UNDER_WORKSPACE")
    identity = load_identity(identity_dir)
    inv = inventory(root, run, identity, config["inventory_max_files"])
    env = read_json(run / "TIA_ENVIRONMENT.json")
    matrix = compatibility(inv, env)
    write_json(run / "TIA_VERSION_COMPATIBILITY.json", matrix)
    manifest = {name: sha256(run / name) for name in ("RUN_CONTEXT.json", "TIA_ENVIRONMENT.json", "TIA_PROJECT_INVENTORY.json", "TIA_VERSION_COMPATIBILITY.json")}
    write_json(run / "INPUT_HASHES.json", manifest)
    write_json(LAB / "logs" / "LAST_INVENTORY.json", dict(run_directory=str(run), input_hashes=manifest))
    log(run / "events.jsonl", "INVENTORY_COMPLETED", descriptor_count=len(inv["descriptors"]), errors=len(inv["errors"]), projects_opened=0)
    print("Inventory descriptors: %d. Errors/gaps: %d. Run plan next." % (len(inv["descriptors"]), len(inv["errors"])), flush=True)


def resolve_inventory(path=None):
    if path:
        p = output_guard(Path(path), LAB)
    else:
        p = output_guard(Path(read_json(LAB / "logs" / "LAST_INVENTORY.json")["run_directory"]), LAB)
    expected = read_json(p / "INPUT_HASHES.json")
    for name, h in expected.items():
        if Path(name).name != name or sha256(p / name) != h:
            raise ValueError("INVENTORY_INPUT_CHANGED:" + name)
    context = read_json(p / "RUN_CONTEXT.json")
    if context["execution_kind"] != "WINDOWS_FIELD" or context["host"].casefold() != platform.node().casefold():
        raise ValueError("INVENTORY_MUST_BE_FROM_THIS_WINDOWS_FIELD_HOST")
    return p


def cmd_plan(args, config):
    field_guard(LAB, Path(config["projects_root"]))
    invdir = resolve_inventory(args.inventory_dir)
    annotations = csv_rows(args.annotations) if args.annotations else []
    inv = read_json(invdir / "TIA_PROJECT_INVENTORY.json")
    matrix = read_json(invdir / "TIA_VERSION_COMPATIBILITY.json")
    plan = make_plan(inv, matrix, annotations, config["max_canaries"], cases=args.case, descriptor_id=args.descriptor_id)
    plan["inventory_directory"] = str(invdir)
    plan["inventory_sha256"] = sha256(invdir / "TIA_PROJECT_INVENTORY.json")
    plan["matrix_sha256"] = sha256(invdir / "TIA_VERSION_COMPATIBILITY.json")
    plan["annotations_source"] = dict(path=str(args.annotations), sha256=sha256(args.annotations)) if args.annotations else None
    run = new_run("plan")
    write_json(run / "TIA_CANARY_PLAN.json", plan)
    plan_hash = sha256(run / "TIA_CANARY_PLAN.json")
    write_json(LAB / "logs" / "LAST_PLAN.json", dict(plan_file=str(run / "TIA_CANARY_PLAN.json"), sha256=plan_hash))
    print("Canary plan (nothing launched):\n" + str(run / "TIA_CANARY_PLAN.json"))
    for r in plan["coverage"]:
        print("  " + r["case"] + ": " + r["state"])
    print("UNKNOWN profiles require content classification; do not infer from project names.")


def build_worker(run):
    powershell(LAB / "scripts" / "Build-Worker.ps1", [], run / "build_worker.log")
    exe = LAB / "bin" / "TiaWorker.exe"
    if not exe.is_file():
        raise FileNotFoundError("WORKER_NOT_BUILT")
    build = read_json(LAB / "bin" / "BUILD_RESULT.json")
    if build["worker_source_sha256"] != sha256(LAB / "src" / "TiaWorker.cs") or build.get('worker_legacy_source_sha256') != sha256(LAB/'src/LegacyV13Acceptance.cs') or build["worker_executable_sha256"] != sha256(exe):
        raise ValueError("BUILD_SOURCE_OR_EXECUTABLE_HASH_MISMATCH")
    return exe


def canonical_generation(version):
    major, minor = version_tuple(version)
    return str(major) + ("." + str(minor) if minor else "")


def worker_outcome(cleanup, worker_result, project_opened):
    if cleanup["timed_out"]:
        return "TIMEOUT", None
    unexpected_exit = cleanup.get("worker_exit_code") not in (0, 2)
    abort = "ABORTED_WORKER_CRASH" if unexpected_exit else ("ABORTED_WORKER_RESULT_MISSING" if not worker_result else None)
    status = worker_result["status"] if worker_result else ("EXPORT_FAILED" if project_opened else "OPEN_FAILED")
    return status, abort


def verify_identity_inputs(inv):
    for item in inv.get("ownership_inputs", {}).get("files", []):
        p = Path(item["path"])
        if not p.is_file() or sha256(p) != item["sha256"]:
            raise ValueError("AUTHORITATIVE_INPUT_CHANGED_REINVENTORY_REQUIRED:" + str(p))


def previous_cleanup_gate(lab_root=LAB, cleanup_review=None):
    pointer = Path(lab_root) / "logs" / "LAST_CANARY.json"
    if not pointer.is_file():
        return
    last = read_json(pointer)
    run = output_guard(Path(last["run_directory"]), Path(lab_root))
    result_file = run / "TIA_CANARY_RESULTS.json"
    if not result_file.is_file() or sha256(result_file) != last.get("results_sha256"):
        raise RuntimeError("PREVIOUS_NATIVE_RESULT_MISSING_OR_CHANGED_REQUIRES_REVIEW")
    previous = read_json(result_file)
    if previous.get("run_state") == "RUNNING":
        raise RuntimeError("PREVIOUS_NATIVE_RUN_INTERRUPTED_REQUIRES_REVIEW")
    for item in previous.get("results", []):
        cleanup = item.get("watchdog")
        if item.get("source_copy") and not cleanup:
            if cleanup_review:
                from cleanup_review import validate
                return validate(cleanup_review, result_file, lab_root)
            raise RuntimeError("PREVIOUS_NATIVE_CLEANUP_EVIDENCE_MISSING_REQUIRES_REVIEW")
        if cleanup and (not cleanup.get("assigned_processes_terminated") or cleanup.get("pre_registration_portal_cleanup_unknown")):
            if cleanup_review:
                from cleanup_review import validate
                return validate(cleanup_review, result_file, lab_root)
            raise RuntimeError("PREVIOUS_NATIVE_CLEANUP_REQUIRES_REVIEW:" + str(result_file))


def cmd_canary(args, config):
    from winjob import run_guarded
    field_guard(LAB, Path(config["projects_root"]))
    cleanup_review = previous_cleanup_gate(cleanup_review=args.cleanup_review)
    admission(config)
    if args.plan_file:
        plan_file = output_guard(Path(args.plan_file), LAB)
    else:
        last = read_json(LAB / "logs" / "LAST_PLAN.json")
        plan_file = output_guard(Path(last["plan_file"]), LAB)
        if sha256(plan_file) != last["sha256"]:
            raise ValueError("PLAN_CHANGED_REPLAN_REQUIRED")
    plan = read_json(plan_file)
    invdir = resolve_inventory(plan["inventory_directory"])
    if plan["inventory_sha256"] != sha256(invdir / "TIA_PROJECT_INVENTORY.json") or plan["matrix_sha256"] != sha256(invdir / "TIA_VERSION_COMPATIBILITY.json"):
        raise ValueError("PLAN_INVENTORY_MISMATCH")
    if not 1 <= len(plan["entries"]) <= min(6, config["max_canaries"]):
        raise ValueError("EMPTY_OR_OVERSIZED_CANARY_PLAN")
    if len({e["descriptor_id"] for e in plan["entries"]}) != len(plan["entries"]):
        raise ValueError("DUPLICATE_CANARY_ENTRIES")
    inv = read_json(invdir / "TIA_PROJECT_INVENTORY.json")
    verify_identity_inputs(inv)
    byid = {d["descriptor_id"]: d for d in inv["descriptors"]}
    matrix = {r["descriptor_id"]: r for r in read_json(invdir / "TIA_VERSION_COMPATIBILITY.json")["rows"]}
    env = read_json(invdir / "TIA_ENVIRONMENT.json")
    apis = {api["api_id"]: api for api in env.get("openness_installations", [])}
    run = new_run("canary")
    result = dict(schema_version=LAB_VERSION, run_state="RUNNING", started_utc=utc(),
                  plan_file=str(plan_file), plan_sha256=sha256(plan_file), inventory_directory=str(invdir),
                  projects_launched=0, results=[], coverage=plan["coverage"], windows_field=True)
    result.update(workers_launched=0, projects_opened=0, portal_start_attempts=0)
    if cleanup_review:
        result["prior_cleanup_review"] = cleanup_review
    write_json(run / "TIA_CANARY_RESULTS.json", result)
    write_json(LAB / "logs" / "LAST_CANARY.json", dict(run_directory=str(run),
               results_sha256=sha256(run / "TIA_CANARY_RESULTS.json")))
    exe = None
    for entry in plan["entries"]:
        try:
            verify_identity_inputs(inv)
        except ValueError as e:
            result["run_state"] = "ABORTED_AUTHORITATIVE_INPUT_CHANGED"
            result["identity_error"] = str(e)
            break
        did = entry["descriptor_id"]
        d = byid.get(did)
        if not d or any(entry.get(k) != d.get(k) for k in ("full_path", "sha256", "container_root", "asset_uuid", "project_key", "kind", "authoritative")):
            raise ValueError("CANARY_SOURCE_OR_OWNERSHIP_TAMPERED:" + did)
        if entry.get("api_id") != matrix[did]["selected_api_id"]:
            raise ValueError("CANARY_OPENER_TAMPERED:" + did)
        item = dict(descriptor_id=did, cases=entry["cases"], source=entry["full_path"],
                    api_id=entry.get("api_id"), status="INVENTORIED_ONLY", run_state="NOT_RUN")
        result["results"].append(item)
        if not entry.get("api_id"):
            item.update(status=matrix[did]["status"], run_state="BLOCKED", reason=matrix[did]["reason"],
                        expected_negative=entry.get("negative_case", False), portal_started=False)
            write_json(run / "TIA_CANARY_RESULTS.json", result)
            continue
        if env.get("openness_group", {}).get("effective_token_member") is not True:
            item.update(status="PROTECTED", run_state="BLOCKED", reason="OPENNESS_EFFECTIVE_GROUP_MEMBERSHIP_NOT_CONFIRMED", portal_started=False)
            write_json(run / "TIA_CANARY_RESULTS.json", result)
            continue
        # V15.1 limits retrieved project directory paths to 143 characters.
        # Keep archive work paths short; full descriptor/asset identity remains
        # in the request, native records and explicit result.job_directory.
        job = output_guard(run / ("a" + str(len(result["results"])) if entry["kind"] == "ARCHIVE" else did), LAB)
        job.mkdir()
        item["job_directory"] = str(job)
        before = None
        try:
            admission(config)
            if exe is None:
                exe = build_worker(run)
            copy, before = stage_source(entry, job, Path(config["projects_root"]), config["max_source_copy_bytes"])
            api = apis[entry["api_id"]]
            dll, hmi = api["engineering_dll"], api.get("hmi_dll")
            if not dll or not dll["exists"] or sha256(dll["path"]) != dll["sha256"]:
                raise ValueError("OPENNESS_DLL_CHANGED_REPROBE_REQUIRED")
            request = dict(descriptor_id=did, descriptor_sha256=entry["sha256"], copy_path=str(copy), kind=entry["kind"],
                           copy_open_mode=config.get("copy_project_open_mode", "SECONDARY"),
                           traversal_scope=config.get("native_traversal_scope", "FULL"),
                           software_topic=config.get("software_export_topic", "ALL"),
                           defer_plc_tag_tables=config.get("defer_plc_tag_tables", False),
                           tag_batch_start_index=config.get("tag_batch_start_index", 0),
                           max_objects_per_navigator=config.get("max_objects_per_navigator", 100000),
                           expected_version=canonical_generation(entry["expected_version"]),
                           portal_generation=canonical_generation(api["portal_version_key"]), api_id=api["api_id"],
                           engineering_dll_path=dll["path"], engineering_dll_sha256=dll["sha256"],
                           assembly_version=dll["assembly_version"],
                           hmi_dll_path=hmi["path"] if hmi and hmi["exists"] else None,
                           hmi_dll_sha256=hmi["sha256"] if hmi and hmi["exists"] else None,
                           hmi_assembly_version=hmi["assembly_version"] if hmi and hmi["exists"] else None,
                           max_native_objects=config["max_native_objects"], max_navigation_depth=config["max_navigation_depth"])
            if getattr(args, 'open_only', False):
                if getattr(args, 'campaign_request', None):
                    raise ValueError('OPEN_ONLY_EXCLUDES_CAMPAIGN_ENUMERATION')
                request['open_only'] = True
            if getattr(args, 'legacy_request', None):
                if getattr(args, 'open_only', False) or getattr(args, 'campaign_request', None) or request['portal_generation'] != '13':
                    raise ValueError('LEGACY_V13_REQUEST_SCOPE_INVALID')
                legacy_path=output_guard(Path(args.legacy_request).resolve(),LAB)
                if legacy_path.stat().st_size > 1024*1024: raise ValueError('LEGACY_REQUEST_TOO_LARGE')
                legacy=read_json(legacy_path)
                if legacy.get('descriptor_id') != did or legacy.get('source_sha256') != entry['sha256']:
                    raise ValueError('LEGACY_REQUEST_SOURCE_MISMATCH')
                request['legacy_v13']=legacy
            if getattr(args, "campaign_request", None):
                campaign_path = output_guard(Path(args.campaign_request).resolve(), LAB)
                if campaign_path.stat().st_size > 8 * 1024 * 1024:
                    raise ValueError("CAMPAIGN_REQUEST_TOO_LARGE")
                campaign = read_json(campaign_path)
                if campaign.get("descriptor_id") != did or campaign.get("source_sha256") != entry["sha256"]:
                    raise ValueError("CAMPAIGN_SOURCE_IDENTITY_MISMATCH")
                request["campaign"] = campaign
                request["campaign_request_sha256"] = sha256(campaign_path)
            item.update(run_state="RUNNING", source_copy=str(copy))
            result["projects_launched"] += 1
            result["workers_launched"] += 1
            print("Canary %s -> Portal %s, API %s" % (did, api["portal_version_key"], api["engineering_version"]), flush=True)
            if cleanup_review:
                from cleanup_review import validate
                validate(args.cleanup_review, Path(cleanup_review["prior_result_path"]), LAB)
            cleanup = run_guarded(exe, job, request, config)
            item["watchdog"] = cleanup  # Keep proven ownership/cleanup even if later normalization fails.
            lifecycle = cleanup.get("portal_lifecycle") or {}
            item["portal_start_attempted"] = bool(lifecycle.get("portal_start_attempted"))
            item["project_opened"] = (job / "project_metadata.json").is_file()
            result["portal_start_attempts"] += int(item["portal_start_attempted"])
            result["projects_opened"] += int(item["project_opened"])
            wrfile = job / "worker_result.json"
            wr = read_json(wrfile) if wrfile.is_file() else None
            status, worker_abort = worker_outcome(cleanup, wr, item["project_opened"])
            normalized = normalize_worker(job, entry, status if not wr or cleanup["timed_out"] else None,
                                          interrupted_operation=cleanup.get("active_operation"))
            item.update(status=status, run_state=wr["run_state"] if wr else "FAILED", watchdog=cleanup,
                        object_status_counts=normalized["object_status_counts"], gap_count=len(normalized["gaps"]),
                        error_count=len(normalized["errors"]), observed_content_profile=normalized["observed_content_profile"],
                        content_profile_complete=normalized["content_profile_complete"],
                        controller_count=normalized["controller_count"], hmi_count=normalized["hmi_count"],
                        native_result_file=str(wrfile) if wr else None)
            if cleanup["timed_out"]:
                item["run_state"] = "TIMED_OUT"
            if worker_abort:
                result["run_state"] = worker_abort
                item["worker_exit_reason"] = "Worker did not return a reliable normal result; inspect exit code and launch log."
            if cleanup.get("resource_abort_reason"):
                result["run_state"] = "ABORTED_RESOURCE_LIMIT"
                item["resource_abort_reason"] = cleanup["resource_abort_reason"]
            if not cleanup["assigned_processes_terminated"] or cleanup["pre_registration_portal_cleanup_unknown"]:
                result["run_state"] = "ABORTED_CLEANUP_NOT_PROVEN"
                item["cleanup_gate_failed"] = True
        except Exception as e:
            failure_status = "EXPORT_FAILED" if item.get("project_opened") else "OPEN_FAILED"
            failure_code = "POSTPROCESSING_FAILED" if item.get("watchdog") else "PREPARE_OR_LAUNCH_FAILED"
            item.update(status=failure_status, run_state="FAILED", reason=str(e))
            log(job / "errors.jsonl", "SUPERVISOR_ERROR", code=failure_code, status=failure_status, message=str(e))
            result["run_state"] = "ABORTED_POSTPROCESSING_FAILURE" if item.get("watchdog") else "ABORTED_PREPARATION_OR_LAUNCH_FAILURE"
        except KeyboardInterrupt:
            item.update(status="TIMEOUT", run_state="INTERRUPTED", reason="OPERATOR_CANCELLED_NOT_OBJECT_FAILURE")
            result["run_state"] = "ABORTED_OPERATOR_CANCELLED"
        finally:
            if before is None and (job / "SOURCE_BEFORE.json").is_file():
                before = read_json(job / "SOURCE_BEFORE.json")
            if before:
                preservation = verify_source(before, entry["kind"])
                write_json(job / "SOURCE_AFTER.json", preservation)
                item["source_unchanged"] = preservation["source_unchanged"]
                if not preservation["source_unchanged"]:
                    result["run_state"] = "ABORTED_SOURCE_PRESERVATION_FAILED"
                    item["raw_results_quarantined"] = True
            write_json(run / "TIA_CANARY_RESULTS.json", result)
        if result["run_state"].startswith("ABORTED"):
            break
    try:
        verify_identity_inputs(inv)
    except ValueError as e:
        result["run_state"] = "ABORTED_AUTHORITATIVE_INPUT_CHANGED"
        result["identity_error"] = str(e)
    if result["run_state"] == "RUNNING":
        result["run_state"] = "COMPLETED_WITH_GAPS" if any(r["run_state"] not in ("COMPLETED",) or r.get("gap_count") for r in result["results"]) else "COMPLETED"
    result["finished_utc"] = utc()
    result["unstarted_descriptor_ids"] = [e["descriptor_id"] for e in plan["entries"] if e["descriptor_id"] not in {r["descriptor_id"] for r in result["results"]}]
    result["canary_cap_respected"] = result["projects_launched"] <= 6
    write_json(run / "TIA_CANARY_RESULTS.json", result)
    write_json(LAB / "logs" / "LAST_CANARY.json", dict(run_directory=str(run), results_sha256=sha256(run / "TIA_CANARY_RESULTS.json")))
    print(result["run_state"] + "\n" + str(run / "TIA_CANARY_RESULTS.json"), flush=True)
    if result["run_state"].startswith("ABORTED"):
        return 2
    return 0


def synthetic_guard_config(config, **overrides):
    """Synthetic fixtures open no Siemens project; keep memory guards and short timeouts."""
    short = dict(config, **overrides)
    short.pop("native_session_deadline_utc", None)
    return short


def cmd_watchdog_test(args, config):
    from winjob import run_guarded
    field_guard(LAB, Path(config["projects_root"]))
    run = new_run("watchdog_test")
    exe = build_worker(run)
    short = synthetic_guard_config(config, worker_total_timeout_seconds=4, worker_operation_timeout_seconds=2, worker_open_timeout_seconds=2)
    cleanup = run_guarded(exe, run, {}, short, self_test=True)
    child = read_json(run / "self_test_child.json") if (run / "self_test_child.json").is_file() else {}
    passed = cleanup["timed_out"] and cleanup["assigned_processes_terminated"] and bool(child.get("child_pid"))
    write_json(run / "WATCHDOG_SELF_TEST.json", dict(passed=passed, cleanup=cleanup, child=child, projects_opened=0,
               siemens_assemblies_loaded=0, limitation="This tests OS worker/child containment, not Siemens broker behavior before GetCurrentProcess."))
    print("WATCHDOG_SELF_TEST: " + ("PASS" if passed else "FAIL") + "\n" + str(run), flush=True)
    return 0 if passed else 2


def cmd_verify(args, config):
    field_guard(LAB, Path(config["projects_root"]))
    path = args.canary_dir or read_json(LAB / "logs" / "LAST_CANARY.json")["run_directory"]
    run = output_guard(Path(path), LAB)
    results = read_json(run / "TIA_CANARY_RESULTS.json")
    checks = []
    for r in results["results"]:
        if not r.get("job_directory"):
            continue
        job = output_guard(Path(r["job_directory"]), LAB)
        if (job / "SOURCE_BEFORE.json").is_file():
            v = verify_source(read_json(job / "SOURCE_BEFORE.json"), "ARCHIVE" if Path(r["source"]).suffix.lower().startswith(".zap") else "PROJECT")
            checks.append(dict(descriptor_id=r["descriptor_id"], **v))
    write_json(run / "REVERIFY_SOURCES.json", dict(checked_utc=utc(), results=checks,
               note="Later external engineering edits can differ from the immediately-after-run preservation snapshot."))
    print(str(run / "REVERIFY_SOURCES.json"))


def cmd_memory_test(args, config):
    from winjob import run_guarded
    field_guard(LAB, Path(config["projects_root"]))
    run = new_run("memory_test")
    exe = build_worker(run)
    short = synthetic_guard_config(config, worker_job_memory_min_bytes=256000000, worker_job_memory_max_bytes=256000000,
                 worker_total_timeout_seconds=30)
    cleanup = run_guarded(exe, run, {}, short, self_test=True, memory_test='PACED' if args.paced else True)
    fixture = read_json(run / "self_test_memory.json") if (run / "self_test_memory.json").is_file() else {}
    policy = cleanup.get("resource_policy") or {}
    hard_limit_passed = (fixture.get("memory_limit_enforced") is True and cleanup["assigned_processes_terminated"]
              and cleanup["worker_exit_code"] == 0 and not cleanup["timed_out"]
              and 0 < policy.get("job_memory_limit_bytes", 0) <= 256000000
              and 0 < fixture.get("allocated_bytes", 0) < policy["job_memory_limit_bytes"])
    early_stop_passed = (cleanup.get("resource_abort_reason") == "JOB_MEMORY_EARLY_STOP_THRESHOLD"
              and cleanup["assigned_processes_terminated"]
              and 0 < policy.get("job_peak_stop_bytes", 0) <= policy.get("peak_job_memory_bytes", 0)
                  < policy.get("job_memory_limit_bytes", 0) <= 256000000)
    passed = hard_limit_passed or early_stop_passed
    write_json(run / "MEMORY_SELF_TEST.json", dict(passed=passed, hard_limit_passed=hard_limit_passed,
               allocation_scenario='PACED_EARLY_STOP' if args.paced else 'BURST_ALLOCATION',
               early_stop_passed=early_stop_passed, cleanup=cleanup, fixture=fixture,
               projects_opened=0, limitation="Synthetic allocation fixture; early-stop success alone does not prove hard-limit enforcement or Siemens completeness."))
    print("MEMORY_SELF_TEST: " + ("PASS" if passed else "FAIL") + "\n" + str(run), flush=True)
    return 0 if passed else 2


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("action", choices=("inventory", "plan", "canary", "watchdog-test", "memory-test", "verify"))
    ap.add_argument("--inventory-dir")
    ap.add_argument("--paced",action='store_true',help='Memory fixture only: 4 MiB allocations every250 ms; native memory limits unchanged')
    ap.add_argument("--plan-file")
    ap.add_argument("--canary-dir")
    ap.add_argument("--annotations")
    ap.add_argument("--identity-dir")
    ap.add_argument("--cleanup-review")
    ap.add_argument("--campaign-request", help="LAB-only identity-bound KM2 campaign request; existing guardian/copy gates remain active.")
    ap.add_argument('--open-only', action='store_true', help='Verified-copy native Open, metadata and cleanup only; no traversal or Export.')
    ap.add_argument('--legacy-request', help='V13 public read-only bounded navigator/export tasks, source and owner bound.')
    ap.add_argument("--case", action="append", choices=CANARY_CASES, help="Plan only the named representative case; may be repeated within the existing cap.")
    ap.add_argument("--descriptor-id", help="Plan only this existing inventoried descriptor; case/version/ownership rules still apply.")
    args = ap.parse_args()
    config = read_json(LAB / "config" / "lab_config.json")
    check_config(config)
    try:
        fn = {"inventory": cmd_inventory, "plan": cmd_plan, "canary": cmd_canary,
              "watchdog-test": cmd_watchdog_test, "memory-test": cmd_memory_test, "verify": cmd_verify}[args.action]
        field_guard(LAB, Path(config["projects_root"]))
        with execution_lock(LAB / "logs" / "execution.lock"):
            code = fn(args, config)
        return code or 0
    except Exception as e:
        print("LAB_BLOCKED: " + str(e), file=sys.stderr, flush=True)
        return 2


if __name__ == "__main__":
    sys.exit(main())
