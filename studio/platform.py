"""Read-only platform facts.

The prototype is CPU-only, but the same module is the seam for the later
Linux sandbox: cgroup quotas, memory accounting, and eventually GPU leases.

Nothing here is privileged. It only reads files that are world-readable inside
the container and falls back to ``psutil``/``os`` when cgroups are absent.
"""
from __future__ import annotations

import math
import os
import platform
import shutil
from pathlib import Path
from typing import Any

try:  # optional on minimal images
    import psutil
except Exception:  # pragma: no cover - exercised only without psutil
    psutil = None  # type: ignore[assignment]


def _read(path: str) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _cgroup_v2_cpu_quota() -> float | None:
    raw = _read("/sys/fs/cgroup/cpu.max")
    if not raw:
        return None
    parts = raw.split()
    if len(parts) != 2 or parts[0] == "max":
        return None
    try:
        quota, period = float(parts[0]), float(parts[1])
    except ValueError:
        return None
    if quota <= 0 or period <= 0:
        return None
    return quota / period


def _cgroup_v1_cpu_quota() -> float | None:
    quota_raw = _read("/sys/fs/cgroup/cpu/cpu.cfs_quota_us")
    period_raw = _read("/sys/fs/cgroup/cpu/cpu.cfs_period_us")
    if not quota_raw or not period_raw:
        return None
    try:
        quota, period = float(quota_raw), float(period_raw)
    except ValueError:
        return None
    if quota <= 0 or period <= 0:
        return None
    return quota / period


def cpu_quota() -> float | None:
    """Return the container CPU quota in cores, or ``None`` if unlimited."""
    return _cgroup_v2_cpu_quota() or _cgroup_v1_cpu_quota()


def _parse_bytes(raw: str | None) -> int | None:
    if not raw or raw == "max":
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    # cgroup v1 uses a huge sentinel for "unlimited".
    if value >= 1 << 60:
        return None
    return value


def _cgroup_v2_memory() -> tuple[int | None, int | None]:
    limit = _parse_bytes(_read("/sys/fs/cgroup/memory.max"))
    used = _parse_bytes(_read("/sys/fs/cgroup/memory.current"))
    return limit, used


def _cgroup_v1_memory() -> tuple[int | None, int | None]:
    limit = _parse_bytes(_read("/sys/fs/cgroup/memory/memory.limit_in_bytes"))
    used = _parse_bytes(_read("/sys/fs/cgroup/memory/memory.usage_in_bytes"))
    return limit, used


def memory() -> tuple[int | None, int | None]:
    """Return ``(limit_bytes, used_bytes)`` for the container if known."""
    limit, used = _cgroup_v2_memory()
    if limit is None:
        limit, used = _cgroup_v1_memory()
    if limit is None and psutil is not None:
        try:
            limit = int(psutil.virtual_memory().total)
        except Exception:
            limit = None
    if used is None and psutil is not None:
        try:
            used = int(psutil.virtual_memory().used)
        except Exception:
            used = None
    return limit, used


def _gib(value: int | None) -> float | None:
    if value is None:
        return None
    return round(value / (1024**3), 2)


def platform_snapshot() -> dict[str, Any]:
    """JSON-safe, non-sensitive facts about the current runtime."""
    quota = cpu_quota()
    limit, used = memory()
    cgroup_limit, _ = _cgroup_v2_memory()
    if cgroup_limit is None:
        cgroup_limit, _ = _cgroup_v1_memory()
    host_cpus = os.cpu_count() or 1
    effective = math.ceil(quota) if quota else host_cpus
    return {
        "os": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "host_cpus": host_cpus,
        "cpu_quota_cores": round(quota, 2) if quota else None,
        "effective_cpus": max(1, int(effective)),
        "memory_limit_gib": _gib(limit),
        "memory_used_gib": _gib(used),
        "disk_free_gib": _gib(shutil.disk_usage("/").free)
        if Path("/").exists()
        else None,
        "hf_space": bool(os.getenv("SPACE_ID") or os.getenv("SPACE_REPO_NAME")),
        "cgroup_limited": quota is not None or cgroup_limit is not None,
    }
