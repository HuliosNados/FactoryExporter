"""Conservative Windows system-memory admission and native job budgets."""
import ctypes
import os
from ctypes import wintypes
from datetime import datetime, timezone


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD)] + [
        (name, ctypes.c_uint64) for name in ("ullTotalPhys", "ullAvailPhys", "ullTotalPageFile",
        "ullAvailPageFile", "ullTotalVirtual", "ullAvailVirtual", "ullAvailExtendedVirtual")]


def system_memory():
    if os.name != "nt":
        raise RuntimeError("WINDOWS_MEMORY_STATUS_REQUIRED")
    data = MEMORYSTATUSEX()
    data.dwLength = ctypes.sizeof(data)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(MEMORYSTATUSEX)]
    kernel.GlobalMemoryStatusEx.restype = wintypes.BOOL
    if not kernel.GlobalMemoryStatusEx(ctypes.byref(data)):
        raise ctypes.WinError(ctypes.get_last_error())
    return dict(total_bytes=data.ullTotalPhys, available_bytes=data.ullAvailPhys,
                used_bytes=data.ullTotalPhys - data.ullAvailPhys, memory_load_percent=data.dwMemoryLoad,
                commit_total_bytes=data.ullTotalPageFile, commit_available_bytes=data.ullAvailPageFile)


def validate_limits(config):
    names = ("system_memory_ceiling_bytes", "system_memory_stop_bytes", "worker_job_memory_max_bytes",
             "worker_job_memory_min_bytes", "memory_safety_margin_bytes")
    for name in names:
        if type(config.get(name)) is not int or config[name] <= 0:
            raise ValueError("INVALID_MEMORY_LIMIT:" + name)
    # Admission receives a policy derived from the current computer, not one VM.
    if not config["system_memory_stop_bytes"] < config["system_memory_ceiling_bytes"]:
        raise ValueError("INVALID_SYSTEM_MEMORY_CEILING")
    if config["system_memory_ceiling_bytes"] - config["system_memory_stop_bytes"] < 500000000:
        raise ValueError("SYSTEM_MEMORY_STOP_MARGIN_TOO_SMALL")
    if not 256000000 <= config["worker_job_memory_min_bytes"] <= config["worker_job_memory_max_bytes"] <= config["system_memory_ceiling_bytes"]:
        raise ValueError("INVALID_WORKER_MEMORY_BUDGET")
    if config["memory_safety_margin_bytes"] < 256000000:
        raise ValueError("MEMORY_ADMISSION_MARGIN_TOO_SMALL")


def deadline_reason(config, now=None):
    deadline = config.get("native_session_deadline_utc")
    if deadline:
        limit = datetime.fromisoformat(deadline)
        if limit.tzinfo is None:
            raise ValueError("SESSION_DEADLINE_MUST_HAVE_TIMEZONE")
        if (now or datetime.now(timezone.utc)) >= limit:
            return "SESSION_DEADLINE_REACHED"
    return None


def stop_reason(config, snapshot):
    reason = deadline_reason(config)
    if reason:
        return reason
    if snapshot["used_bytes"] < config["system_memory_stop_bytes"]:
        return None
    # On <= 10 GiB workstations backed by Windows pagefile commit, transient
    # physical RAM dips while TIA Portal loads are normal paging, not OOM.
    # Emergency-stop only when physical RAM or Windows commit is genuinely exhausted.
    total = snapshot.get("total_bytes") or 0
    commit_avail = snapshot.get("commit_available_bytes")
    if 0 < total <= 10 * 1024 ** 3 and commit_avail is not None:
        if snapshot.get("available_bytes", 0) >= 128 * 1024 ** 2 and commit_avail >= 512 * 1024 ** 2:
            return None
    return "SYSTEM_MEMORY_STOP_THRESHOLD"


def admission(config, snapshot=None):
    validate_limits(config)
    snapshot = snapshot or system_memory()
    reason = stop_reason(config, snapshot)
    if reason:
        raise RuntimeError(reason)
    # Admission still requires room below the early stop threshold. Job private
    # commit is not physical RAM: on <= 10 GiB workstations that rely on Windows
    # pagefile for TIA Portal's ~2-4 GiB startup commit, bound commit by available
    # pagefile headroom (up to 6 GiB / worker_job_memory_max_bytes) rather than
    # starving the Job Object at free physical RAM (~1.3 GiB).
    stop_headroom = config["system_memory_stop_bytes"] - snapshot["used_bytes"] - config["memory_safety_margin_bytes"]
    if stop_headroom < config["worker_job_memory_min_bytes"]:
        raise RuntimeError("INSUFFICIENT_SYSTEM_MEMORY_HEADROOM")
    phys_budget = config["system_memory_ceiling_bytes"] - snapshot["used_bytes"] - config["memory_safety_margin_bytes"]
    total = snapshot.get("total_bytes") or 0
    commit_avail = snapshot.get("commit_available_bytes")
    if 0 < total <= 10 * 1024 ** 3 and commit_avail is not None:
        commit_budget = max(0, commit_avail - config["memory_safety_margin_bytes"])
        budget = min(config["worker_job_memory_max_bytes"], max(phys_budget, min(6 * 1024 ** 3, commit_budget)))
    else:
        budget = min(config["worker_job_memory_max_bytes"], phys_budget)
    return dict(system_memory=snapshot, job_memory_limit_bytes=budget,
                system_stop_bytes=config["system_memory_stop_bytes"],
                system_ceiling_bytes=config["system_memory_ceiling_bytes"])
