"""Validate fresh OS/API quiescence evidence for one explicitly reviewed native retry."""
import argparse
import re
from datetime import datetime, timezone
from pathlib import Path

from core import read_json, write_json, sha256, output_guard, utc


def assert_quiescent(snapshot, prior_pids):
    for process in snapshot["processes"]:
        name = (process.get("Name") or "").casefold()
        path = (process.get("ExecutablePath") or "").replace("/", "\\").casefold()
        command = (process.get("CommandLine") or "").casefold()
        if (process["ProcessId"] in prior_pids or name in ("tiaworker.exe", "siemens.automation.portal.exe")
                or re.search(r"\\portal v\d+(?:_\d+)?\\", path) or "siemens.automation.opns.loader" in command):
            raise RuntimeError("REVIEW_OS_NOT_QUIESCENT:pid=" + str(process["ProcessId"]))


def validate(review_file, prior_file, lab_root, now=None):
    review_file = output_guard(Path(review_file), Path(lab_root))
    review = read_json(review_file)
    if review.get("prior_result_sha256") != sha256(prior_file) or Path(review["prior_result_path"]).resolve() != Path(prior_file).resolve():
        raise RuntimeError("CLEANUP_REVIEW_IS_FOR_DIFFERENT_RUN")
    age = ((now or datetime.now(timezone.utc)) - datetime.fromisoformat(review["reviewed_utc"])).total_seconds()
    if not 0 <= age <= 180:
        raise RuntimeError("CLEANUP_REVIEW_EXPIRED")
    prior = read_json(prior_file)
    if len(prior["results"]) != 1:
        raise RuntimeError("REVIEW_ONLY_SUPPORTS_SINGLE_ABORT")
    item = prior["results"][0]
    if prior["run_state"] == "ABORTED_CLEANUP_NOT_PROVEN":
        previous = item["watchdog"]
    elif prior["run_state"] == "ABORTED_PREPARATION_OR_LAUNCH_FAILURE" and not item.get("watchdog") and item.get("job_directory"):
        # A historical normalizer failure could omit cleanup from the result
        # while leaving the guardian's own immutable sidecar. Pin that exact
        # sidecar, require registered ownership, and still require fresh OS/API.
        sidecar = output_guard(Path(item["job_directory"]) / "WATCHDOG_CLEANUP.json", Path(lab_root))
        record = review.get("evidence", {}).get("prior_cleanup_sidecar") or {}
        if Path(record.get("path", "")).resolve() != sidecar.resolve() or record.get("sha256") != sha256(sidecar):
            raise RuntimeError("REVIEW_PRIOR_SIDECAR_MISSING_OR_CHANGED")
        previous = read_json(sidecar)
        ownership = previous.get("portal_ownership") or {}
        if not previous.get("portal_cleanup_proven") or previous.get("pre_registration_portal_cleanup_unknown") or not ownership.get("registered_before_open") or not ownership.get("assigned_to_guardian_job"):
            raise RuntimeError("REVIEW_SIDECAR_OWNERSHIP_NOT_PROVEN")
    else:
        raise RuntimeError("REVIEW_ONLY_SUPPORTS_SINGLE_KNOWN_ABORT")
    if not previous.get("assigned_processes_terminated") or previous.get("job_process_ids_after"):
        raise RuntimeError("PREVIOUS_JOB_CLEANUP_NOT_CONFIRMED")
    evidence = {}
    for key, record in review["evidence"].items():
        path = output_guard(Path(record["path"]), Path(lab_root))
        if sha256(path) != record["sha256"]:
            raise RuntimeError("CLEANUP_REVIEW_EVIDENCE_CHANGED:" + key)
        evidence[key] = read_json(path)
    inspected = evidence["api_inspection"]
    inspection_age = ((now or datetime.now(timezone.utc)) - datetime.fromisoformat(inspected["utc"])).total_seconds()
    if not 0 <= inspection_age <= 180:
        raise RuntimeError("CLEANUP_REVIEW_API_SAMPLE_EXPIRED")
    if inspected.get("run_state") != "COMPLETED" or inspected.get("portals") != []:
        raise RuntimeError("REVIEW_API_NOT_QUIESCENT")
    if inspected.get("api_id") != prior["results"][0]["api_id"]:
        raise RuntimeError("REVIEW_WRONG_API_GENERATION")
    for key in ("portal_create_calls", "attach_calls", "dispose_calls", "project_open_calls"):
        if inspected.get(key) != 0:
            raise RuntimeError("REVIEW_NOT_READ_ONLY")
    cleanup = evidence["inspection_cleanup"]
    if cleanup.get("worker_exit_code") != 0 or cleanup.get("timed_out") or not cleanup.get("assigned_processes_terminated"):
        raise RuntimeError("REVIEW_INSPECTOR_DID_NOT_COMPLETE_CLEANLY")
    for key in ("os_before", "os_after"):
        assert_quiescent(evidence[key], set(previous["job_process_ids_before"]))
        sample_age = ((now or datetime.now(timezone.utc)) - datetime.fromisoformat(evidence[key]["checked_utc"])).total_seconds()
        if not 0 <= sample_age <= 180:
            raise RuntimeError("CLEANUP_REVIEW_OS_SAMPLE_EXPIRED")
    return review


def main():
    from lab import LAB, new_run
    parser = argparse.ArgumentParser()
    parser.add_argument("--inspection-dir", required=True)
    args = parser.parse_args()
    inspection = output_guard(Path(args.inspection_dir).resolve(), LAB)
    prior = read_json(LAB / "logs" / "LAST_CANARY.json")
    prior_file = output_guard(Path(prior["run_directory"]) / "TIA_CANARY_RESULTS.json", LAB)
    if sha256(prior_file) != prior["results_sha256"]:
        raise RuntimeError("PRIOR_RESULT_CHANGED")
    names = dict(api_inspection="portal_inspection.json", inspection_cleanup="WATCHDOG_CLEANUP.json",
                 os_before="OS_PROCESSES_BEFORE.json", os_after="OS_PROCESSES_AFTER.json")
    run = new_run("cleanup_review")
    review_file = run / "CLEANUP_REVIEW.json"
    review = dict(reviewed_utc=utc(), reviewer="CODEX_AGENT_MANUAL_EVIDENCE_REVIEW",
                  prior_result_path=str(prior_file), prior_result_sha256=sha256(prior_file),
                  basis="CURRENT_OS_AND_SELECTED_SIEMENS_API_QUIESCENT_AFTER_VERIFIED_OWN_JOB_TERMINATION",
                  historical_portal_cleanup_proven=False,
                  limitation="Fresh quiescence clearance for one bounded retry; does not rewrite historical API-owned cleanup proof.",
                  evidence={key: dict(path=str(inspection / name), sha256=sha256(inspection / name)) for key, name in names.items()})
    previous = read_json(prior_file)
    if previous["run_state"] == "ABORTED_PREPARATION_OR_LAUNCH_FAILURE" and len(previous["results"]) == 1 and not previous["results"][0].get("watchdog"):
        sidecar = output_guard(Path(previous["results"][0]["job_directory"]) / "WATCHDOG_CLEANUP.json", LAB)
        review["evidence"]["prior_cleanup_sidecar"] = dict(path=str(sidecar), sha256=sha256(sidecar))
    write_json(review_file, review)
    validate(review_file, prior_file, LAB)
    print(review_file)


if __name__ == "__main__":
    main()
