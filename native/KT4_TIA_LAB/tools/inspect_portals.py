"""Bounded read-only Siemens process enumeration; never creates or attaches a Portal."""
import argparse
import json
import subprocess
from pathlib import Path

from core import read_json, write_json, sha256, execution_lock, utc
from lab import LAB, new_run, build_worker, check_config, windows_powershell_env
from winjob import run_guarded


def _decode_powershell_output(raw):
    if isinstance(raw, str):
        return raw
    if not raw:
        return ""
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="replace")


def processes():
    command = (
        "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
        "@(Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,ExecutablePath,CreationDate,CommandLine) | "
        "ConvertTo-Json -Depth 3 -Compress"
    )
    result = subprocess.run(["powershell.exe", "-NoProfile", "-Command", command],
                            capture_output=True, check=True, timeout=15, env=windows_powershell_env(),
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    text = _decode_powershell_output(result.stdout).strip()
    rows = json.loads(text) if text else []
    if rows is None:
        rows = []
    return dict(checked_utc=utc(), processes=rows if isinstance(rows, list) else [rows])


def select_api(environment, api_id):
    matches = [api for api in environment["openness_installations"] if api["api_id"] == api_id]
    if len(matches) != 1 or not matches[0].get("engineering_dll"):
        raise RuntimeError("INSPECTION_SELECTED_API_UNAVAILABLE")
    return matches[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-id", help="Exact inventoried API; defaults to the single latest native run API.")
    parser.add_argument('--environment-file', help='Fresh hash-pinned environment metadata for newly installed exact generations.')
    args = parser.parse_args()
    config = read_json(LAB / "config" / "lab_config.json")
    check_config(config)
    with execution_lock(LAB / "logs" / "execution.lock"):
        api_id = args.api_id
        if not api_id:
            last = read_json(LAB / "logs" / "LAST_CANARY.json")
            previous_file = Path(last["run_directory"]) / "TIA_CANARY_RESULTS.json"
            if sha256(previous_file) != last["results_sha256"]:
                raise RuntimeError("PREVIOUS_NATIVE_RESULT_CHANGED")
            previous = read_json(previous_file)
            if len(previous["results"]) != 1:
                raise RuntimeError("INSPECTION_REQUIRES_EXPLICIT_API_FOR_MULTIPLE_RESULTS")
            api_id = previous["results"][0]["api_id"]
        run = new_run("inspect_portals")
        write_json(run / "OS_PROCESSES_BEFORE.json", processes())
        environment_path = Path(args.environment_file).resolve() if args.environment_file else LAB / 'logs/session_20261010/ENVIRONMENT_REPROBE.json'
        from core import output_guard
        environment_path=output_guard(environment_path,LAB)
        env=read_json(environment_path)
        write_json(run/'ENVIRONMENT_PIN.json',dict(path=str(environment_path),sha256=sha256(environment_path)))
        api = select_api(env, api_id)
        dll = api["engineering_dll"]
        if sha256(dll["path"]) != dll["sha256"]:
            raise RuntimeError("API_DLL_CHANGED")
        request = dict(api_id=api["api_id"], engineering_dll_path=dll["path"],
                       engineering_dll_sha256=dll["sha256"], assembly_version=dll["assembly_version"])
        from lab import canonical_generation
        request['portal_generation']=canonical_generation(api['portal_version_key'])
        exe = build_worker(run)
        short = dict(config, worker_total_timeout_seconds=45, worker_operation_timeout_seconds=30)
        # This worker only calls GetProcesses: no Create/Attach/Open/Dispose of a
        # Portal or project. Closing the project-session gate must not prevent
        # the final read-only cleanup audit. All resource ceilings stay intact.
        short.pop('native_session_deadline_utc',None)
        write_json(run/'INSPECTION_POLICY.json',dict(project_session_calls_permitted=False,
            policy='READ_ONLY_PROCESS_AUDIT_AFTER_PROJECT_SESSION_GATE_CLOSED',config=short))
        cleanup = run_guarded(exe, run, request, short, inspect_portals=True)
        write_json(run / "OS_PROCESSES_AFTER.json", processes())
        inspection = read_json(run / "portal_inspection.json") if (run / "portal_inspection.json").is_file() else {}
        summary = dict(run_directory=str(run), inspection=inspection, cleanup=cleanup,
                       historical_canary_unchanged=True, new_portal_created=False)
        write_json(run / "INSPECTION_SUMMARY.json", summary)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if inspection.get("run_state") == "COMPLETED" and cleanup["assigned_processes_terminated"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
