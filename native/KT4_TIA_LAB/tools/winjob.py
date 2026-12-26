"""Windows-only Job Object guardian. No image-name killing, no foreign sessions.

Worker is created suspended -> assigned to KILL_ON_JOB_CLOSE job -> resumed.
The native worker must register its API-owned Portal in the SAME job before open.
"""
import ctypes
import json
import os
import subprocess
import time
import uuid
from ctypes import wintypes as w
from datetime import datetime, timezone
from pathlib import Path

from core import read_json, write_json, utc, log
from resource_guard import admission, system_memory, stop_reason
from live_journal import read_live_json, latest_operation
from guardian_timing import GuardianTiming


class STARTUPINFO(ctypes.Structure):
    _fields_ = [("cb", w.DWORD), ("lpReserved", w.LPWSTR), ("lpDesktop", w.LPWSTR),
                ("lpTitle", w.LPWSTR), ("dwX", w.DWORD), ("dwY", w.DWORD),
                ("dwXSize", w.DWORD), ("dwYSize", w.DWORD), ("dwXCountChars", w.DWORD),
                ("dwYCountChars", w.DWORD), ("dwFillAttribute", w.DWORD),
                ("dwFlags", w.DWORD), ("wShowWindow", w.WORD), ("cbReserved2", w.WORD),
                ("lpReserved2", ctypes.POINTER(ctypes.c_byte)), ("hStdInput", w.HANDLE),
                ("hStdOutput", w.HANDLE), ("hStdError", w.HANDLE)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", w.HANDLE), ("hThread", w.HANDLE), ("dwProcessId", w.DWORD), ("dwThreadId", w.DWORD)]


class BASIC_LIMIT(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", w.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", w.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", w.DWORD), ("SchedulingClass", w.DWORD)]


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in ("ReadOperationCount", "WriteOperationCount",
                "OtherOperationCount", "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class EXTENDED_LIMIT(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", BASIC_LIMIT), ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


class WinJob:
    def __init__(self, memory_limit_bytes=0):
        if os.name != "nt":
            raise RuntimeError("WINDOWS_JOB_OBJECT_REQUIRED")
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.k.CreateJobObjectW.argtypes = [ctypes.c_void_p, w.LPCWSTR]
        self.k.CreateJobObjectW.restype = w.HANDLE
        self.k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
        self.k.SetInformationJobObject.restype = w.BOOL
        self.k.QueryInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.c_void_p]
        self.k.QueryInformationJobObject.restype = w.BOOL
        self.k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
        self.k.AssignProcessToJobObject.restype = w.BOOL
        self.k.CreateProcessW.argtypes = [w.LPCWSTR, w.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
                                       w.BOOL, w.DWORD, ctypes.c_void_p, w.LPCWSTR,
                                       ctypes.POINTER(STARTUPINFO), ctypes.POINTER(PROCESS_INFORMATION)]
        self.k.CreateProcessW.restype = w.BOOL
        self.k.ResumeThread.argtypes = [w.HANDLE]
        self.k.ResumeThread.restype = w.DWORD
        self.k.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
        self.k.WaitForSingleObject.restype = w.DWORD
        self.k.TerminateJobObject.argtypes = [w.HANDLE, w.UINT]
        self.k.TerminateJobObject.restype = w.BOOL
        self.k.TerminateProcess.argtypes = [w.HANDLE, w.UINT]
        self.k.TerminateProcess.restype = w.BOOL
        self.k.GetExitCodeProcess.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
        self.k.GetExitCodeProcess.restype = w.BOOL
        self.k.CloseHandle.argtypes = [w.HANDLE]
        self.k.CloseHandle.restype = w.BOOL
        self.name = "Local\\KT4_TIA_LAB_" + uuid.uuid4().hex
        self.handle = self.k.CreateJobObjectW(None, self.name)
        self.proc = PROCESS_INFORMATION()
        self.started = False
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = EXTENDED_LIMIT()
        # Do NOT allow breakaway; no inherited handle. Last guardian exit kills assigned processes.
        limits.BasicLimitInformation.LimitFlags = 0x2000
        if memory_limit_bytes:
            limits.BasicLimitInformation.LimitFlags |= 0x200
            limits.JobMemoryLimit = memory_limit_bytes
        if not self.k.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            self.close()
            raise ctypes.WinError(ctypes.get_last_error())
        actual = EXTENDED_LIMIT()
        if not self.k.QueryInformationJobObject(self.handle, 9, ctypes.byref(actual), ctypes.sizeof(actual), None):
            self.close()
            raise ctypes.WinError(ctypes.get_last_error())
        # Windows rounds committed-memory limits to pages. A rounded-down limit is safe.
        if memory_limit_bytes and (not 0 < actual.JobMemoryLimit <= memory_limit_bytes or not actual.BasicLimitInformation.LimitFlags & 0x200):
            self.close()
            raise RuntimeError("WINDOWS_JOB_MEMORY_LIMIT_NOT_CONFIRMED:requested=%s,actual=%s,flags=%s" %
                               (memory_limit_bytes, actual.JobMemoryLimit, actual.BasicLimitInformation.LimitFlags))
        self.memory_limit_bytes = actual.JobMemoryLimit

    def start(self, executable, args, cwd):
        si = STARTUPINFO()
        si.cb = ctypes.sizeof(si)
        cmd = ctypes.create_unicode_buffer(subprocess.list2cmdline([str(executable)] + list(args)))
        ok = self.k.CreateProcessW(str(executable), cmd, None, None, False, 0x4, None,
                                  str(cwd), ctypes.byref(si), ctypes.byref(self.proc))
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
        self.started = True
        if not self.k.AssignProcessToJobObject(self.handle, self.proc.hProcess):
            error = ctypes.get_last_error()
            # Suspended worker has not executed anything; exact process handle only.
            self.k.TerminateProcess(self.proc.hProcess, 90)
            raise OSError(error, "WORKER_JOB_ASSIGNMENT_FAILED")
        if self.k.ResumeThread(self.proc.hThread) == 0xFFFFFFFF:
            raise ctypes.WinError(ctypes.get_last_error())

    def exited(self):
        result = self.k.WaitForSingleObject(self.proc.hProcess, 0)
        if result == 0xFFFFFFFF:
            raise ctypes.WinError(ctypes.get_last_error())
        return result == 0

    def exit_code(self):
        code = w.DWORD()
        if not self.k.GetExitCodeProcess(self.proc.hProcess, ctypes.byref(code)):
            raise ctypes.WinError(ctypes.get_last_error())
        return code.value

    def pids(self):
        # JobObjectBasicProcessIdList: DWORD count, DWORD list count, ULONG_PTR PIDs.
        for capacity in (64, 1024, 16384):
            data = ctypes.create_string_buffer(8 + ctypes.sizeof(ctypes.c_size_t) * capacity)
            if self.k.QueryInformationJobObject(self.handle, 3, data, len(data), None):
                count = w.DWORD.from_buffer(data, 4).value
                array = (ctypes.c_size_t * count).from_buffer(data, 8)
                return list(array)
            if ctypes.get_last_error() != 234:
                raise ctypes.WinError(ctypes.get_last_error())
        raise RuntimeError("JOB_PROCESS_LIST_OVERFLOW")

    def memory_info(self):
        data = EXTENDED_LIMIT()
        if not self.k.QueryInformationJobObject(self.handle, 9, ctypes.byref(data), ctypes.sizeof(data), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return dict(job_memory_limit_bytes=data.JobMemoryLimit, peak_job_memory_bytes=data.PeakJobMemoryUsed)

    def terminate_and_verify(self, seconds):
        before = self.pids()
        ok = self.k.TerminateJobObject(self.handle, 124)
        deadline = time.monotonic() + seconds
        after = before
        exited = not (self.started and self.proc.hProcess)
        while True:
            after = self.pids()
            if not exited:
                exited = self.exited()
            if not after and exited:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if not after and not exited:
                wait_ms = max(1, min(100, int(remaining * 1000)))
                result = self.k.WaitForSingleObject(self.proc.hProcess, wait_ms)
                if result == 0xFFFFFFFF:
                    raise ctypes.WinError(ctypes.get_last_error())
                exited = result == 0
                if exited:
                    after = self.pids()
                    if not after:
                        break
            else:
                time.sleep(min(0.1, remaining))
        return dict(terminate_job_requested=bool(ok), job_process_ids_before=before,
                    job_process_ids_after=after, assigned_processes_terminated=(not after and exited),
                    basis="OWN_JOB_HANDLE_ONLY_NO_IMAGE_NAME_KILL")

    def close(self):
        for handle in (self.proc.hThread, self.proc.hProcess, self.handle):
            if handle:
                self.k.CloseHandle(handle)
        self.handle = None


def run_guarded(executable, jobdir, request, config, self_test=False, memory_test=False, inspect_portals=False,
                *, stop_requested=None, progress=None):
    """Always bounded by total and per-operation timers; preserve partial journal."""
    jobdir = Path(jobdir)
    resource_policy = admission(config) if config.get("system_memory_stop_bytes") else None
    guardian = WinJob(memory_limit_bytes=resource_policy["job_memory_limit_bytes"]) if resource_policy else WinJob()
    if resource_policy:
        resource_policy["windows_applied_job_memory_limit_bytes"] = guardian.memory_limit_bytes
        # The hard Windows commit limit may surface inside Siemens as OOM or
        # StackOverflow. Stop our own job before that boundary when observable.
        # A large allocation between polls can still reach the hard limit.
        reserve = min(32 * 1024 * 1024, guardian.memory_limit_bytes // 10)
        resource_policy["job_peak_stop_bytes"] = guardian.memory_limit_bytes - reserve
    request = dict(request, job_name=guardian.name)
    request_path = jobdir / "request.json"
    write_json(request_path, request)
    timed_out, timeout_reason, worker_exit, cleanup = False, None, None, None
    active_seen, active_id, active_start = None, None, time.monotonic()
    resource_abort_reason = None
    stopped = False
    last_progress = 0.0
    peak_system_memory = resource_policy["system_memory"]["used_bytes"] if resource_policy else 0
    last_memory_log = 0.0
    last_process_sample = 0.0
    previous_job_pids = None
    guard_poll_count, guard_poll_max_gap, last_guard_poll = 0, 0.0, None
    phase_timing = GuardianTiming()
    started = time.monotonic()
    diagnostic = request.get('memory_diagnostic') is not None
    if diagnostic:
        from memory_metrics import job_sample
    try:
        fixture_flag = "--self-test-memory-paced" if memory_test=='PACED' else "--self-test-memory" if memory_test else "--self-test-hang"
        extra = ["--inspect-portals"] if inspect_portals else ([fixture_flag] if self_test else [])
        guardian.start(executable, ["--request", str(request_path)] + extra, jobdir)
        write_json(jobdir / "guardian.json", dict(worker_pid=guardian.proc.dwProcessId,
                   job_name=guardian.name, started_utc=utc(), version_isolated=True,
                   resource_policy=resource_policy))
        while not phase_timing.call('WORKER_EXIT_QUERY', guardian.exited):
            now = time.monotonic()
            if now - last_process_sample >= 1:
                job_pids = sorted(phase_timing.call('OWN_JOB_PROCESS_QUERY', guardian.pids))
                if job_pids != previous_job_pids:
                    phase_timing.call('OWN_PID_LOG_IO', log, jobdir / "OWN_JOB_PROCESSES.jsonl", "OWN_JOB_PROCESS_SET",
                        job_name=guardian.name, process_ids=job_pids,
                        basis="QUERY_INFORMATION_OF_OWN_JOB_HANDLE_ONLY")
                    previous_job_pids = job_pids
                last_process_sample = now
            if resource_policy:
                try:
                    guard_poll_time = time.monotonic()
                    if last_guard_poll is not None:
                        guard_poll_max_gap = max(guard_poll_max_gap, guard_poll_time-last_guard_poll)
                    last_guard_poll = guard_poll_time
                    guard_poll_count += 1
                    memory = phase_timing.call('SAFETY_SYSTEM_MEMORY', system_memory)
                    peak_system_memory = max(peak_system_memory, memory["used_bytes"])
                    resource_abort_reason = stop_reason(config, memory)
                    job_memory = phase_timing.call('SAFETY_JOB_MEMORY', guardian.memory_info)
                    resource_policy.update(job_memory)
                    if not resource_abort_reason and job_memory["peak_job_memory_bytes"] >= resource_policy["job_peak_stop_bytes"]:
                        resource_abort_reason = "JOB_MEMORY_EARLY_STOP_THRESHOLD"
                    if now - last_memory_log >= 1 or resource_abort_reason:
                        phase_timing.call('MEMORY_LOG_IO', log, jobdir / "MEMORY_SAMPLES.jsonl", "SYSTEM_MEMORY", **memory, **job_memory,
                            job_peak_stop_bytes=resource_policy["job_peak_stop_bytes"])
                        last_memory_log = now
                except Exception as e:
                    resource_abort_reason = "MEMORY_MONITOR_FAILED:" + str(e)
                if resource_abort_reason:
                    timed_out, timeout_reason = True, resource_abort_reason
                    break
            if diagnostic:
                # Safety checks above always run before the additional read-only telemetry.
                with phase_timing.phase('PORTAL_OWNERSHIP_IO'):
                    ownership = read_live_json(jobdir / 'portal_ownership.json') if (jobdir / 'portal_ownership.json').exists() else None
                sample = phase_timing.call('DIAGNOSTIC_COUNTERS', job_sample, guardian, guardian.proc.dwProcessId,
                    ownership.get('portal_pid') if ownership else None)
                with phase_timing.phase('DIAGNOSTIC_OPERATION_IO'):
                    diagnostic_operation = read_live_json(jobdir / 'active_operation.json') if (jobdir / 'active_operation.json').exists() else None
                phase_timing.call('DIAGNOSTIC_LOG_IO', log, jobdir / 'DIAGNOSTIC_MEMORY.jsonl', 'SAMPLE', elapsed_seconds=now-started,
                    operation=diagnostic_operation, **sample)
            if now - started > config["worker_total_timeout_seconds"]:
                timed_out, timeout_reason = True, "TOTAL_TIMEOUT"
                break
            active = jobdir / "active_operation.json"
            try:
                with phase_timing.phase('ACTIVE_JOURNAL_IO'):
                    current = read_live_json(active) if active.is_file() else None
            except (OSError, ValueError):
                current = None
            if current:
                active_seen = current
                op_id = current.get("operation_id")
                if op_id != active_id:
                    active_id, active_start = op_id, now
                timeout = config["worker_open_timeout_seconds"] if current.get("phase") in ("PORTAL_START", "OPEN", "RETRIEVE") else config["worker_operation_timeout_seconds"]
                if now - active_start > timeout:
                    timed_out, timeout_reason = True, "OPERATION_TIMEOUT:" + str(current.get("phase"))
                    break
            if stop_requested is not None and stop_requested():
                stopped = True
                break
            if progress is not None and now - last_progress >= 1:
                progress(active_seen)
                last_progress = now
            phase_timing.call('SLEEP', time.sleep, 0.2)
        if not timed_out and not stopped:
            worker_exit = guardian.exit_code()
        if resource_policy:
            try:
                resource_policy.update(guardian.memory_info())
            except Exception as e:
                resource_abort_reason = resource_abort_reason or "MEMORY_MONITOR_FAILED:" + str(e)
                timed_out, timeout_reason = True, resource_abort_reason
                resource_policy["final_job_memory_query_error"] = str(e)
        # Also terminate residual assigned Portal children on normal exit; never a user's Portal by name.
        if diagnostic:
            ownership = read_live_json(jobdir / 'portal_ownership.json') if (jobdir / 'portal_ownership.json').exists() else None
            log(jobdir / 'DIAGNOSTIC_MEMORY.jsonl', 'BEFORE_CLEANUP', elapsed_seconds=time.monotonic()-started,
                **job_sample(guardian, guardian.proc.dwProcessId, ownership.get('portal_pid') if ownership else None))
        cleanup = guardian.terminate_and_verify(config["cleanup_timeout_seconds"])
        if diagnostic:
            log(jobdir / 'DIAGNOSTIC_MEMORY.jsonl', 'AFTER_CLEANUP', elapsed_seconds=time.monotonic()-started,
                **job_sample(guardian, guardian.proc.dwProcessId))
        # Resource abort is handled before journal IO; refresh only after owned
        # processes have stopped, so diagnostics never postpone memory cleanup.
        if timed_out or stopped:
            try:
                active_seen = latest_operation(read_live_json(jobdir / "active_operation.json"), active_seen)
                cleanup["active_operation_basis"] = "LATEST_COMPLETE_ATOMIC_JOURNAL_AFTER_OWN_JOB_CLEANUP"
            except (OSError, ValueError) as error:
                cleanup["active_operation_basis"] = "LAST_POLLED_ATOMIC_JOURNAL_NOT_EXACT_STOP_INSTRUCTION"
                cleanup["post_cleanup_journal_error"] = str(error)
    finally:
        if cleanup is None:
            try:
                cleanup = guardian.terminate_and_verify(config["cleanup_timeout_seconds"])
            except Exception as e:
                cleanup = dict(assigned_processes_terminated=False, error=str(e))
        guardian.close()
        if resource_policy:
            try:
                after_memory = system_memory()
                peak_system_memory = max(peak_system_memory, after_memory["used_bytes"])
                cleanup["system_memory_after_cleanup"] = after_memory
                log(jobdir / "MEMORY_SAMPLES.jsonl", "SYSTEM_MEMORY_AFTER_CLEANUP", **after_memory)
            except Exception as e:
                cleanup["post_cleanup_memory_error"] = str(e)
        ownership = jobdir / "portal_ownership.json"
        owned = read_json(ownership) if ownership.is_file() else None
        lifecycle_path = jobdir / "portal_lifecycle.json"
        lifecycle = read_json(lifecycle_path) if lifecycle_path.is_file() else None
        cleanup.update(portal_ownership=owned, timed_out=timed_out, timeout_reason=timeout_reason,
                       worker_exit_code=worker_exit, active_operation=active_seen, portal_lifecycle=lifecycle,
                       resource_abort_reason=resource_abort_reason, resource_policy=resource_policy,
                       peak_system_memory_bytes=peak_system_memory)
        if stop_requested is not None:
            cleanup["stopped"] = stopped
        # Actual safety-monitor intervals, distinct from throttled diagnostic/log intervals.
        # Scalars only; no per-poll journal IO or retained process/object snapshots.
        cleanup['guardian_memory_poll_timing'] = dict(poll_count=guard_poll_count,
            max_interval_seconds=guard_poll_max_gap, requested_sleep_seconds=0.2,
            basis='MONOTONIC_START_OF_ACTUAL_SAFETY_MEMORY_CHECK',
            hard_realtime_guarantee=False)
        cleanup['guardian_phase_wall_timing'] = phase_timing.snapshot()
        # A hang before GetCurrentProcess may leave a broker-created Portal outside the job.
        # Explicit unknown => no claim of full Portal cleanup, and abort next canary.
        cleanup["portal_cleanup_proven"] = bool(owned and owned.get("assigned_to_guardian_job") and cleanup["assigned_processes_terminated"])
        cleanup["pre_registration_portal_cleanup_unknown"] = bool(not owned and not self_test and not inspect_portals and
            (timed_out or worker_exit is None or (lifecycle and lifecycle.get("portal_start_attempted"))))
        write_json(jobdir / "WATCHDOG_CLEANUP.json", cleanup)
    return cleanup
