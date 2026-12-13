"""Hardware-Erkennung (Host + Container/cgroup + GPU-Modus) – portabel für ZeroGPU, Dedicated GPU & CPU-only.

Liest KEINE Secrets aus `os.environ` – Laufzeitwerte kommen aus `runtime_config.get_config()`.
Kindprozess-Umgebungen werden strikt als Allowlist gebaut (`build_child_env`), niemals aus `os.environ` kopiert.
"""
from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import psutil

from runtime_config import SENSITIVE_ENV_RE, get_config

_GPU_CACHE: dict[str, Any] = {"ts": 0.0, "data": []}
CPU_MODEL: str | None = None

# Basis-Env, die jeder Kindprozess braucht – komplett frei von Tokens/Cookies/Session-Daten.
SAFE_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "TZ", "TERM")
THREAD_ENV_VARS = (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "RAYON_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "BLIS_NUM_THREADS",
)


def _read(path: str) -> str | None:
    try:
        return Path(path).read_text("utf-8").strip()
    except OSError:
        return None


def cgroup_cpu_quota() -> float | None:
    raw = _read("/sys/fs/cgroup/cpu.max")
    if raw:
        parts = raw.split()
        if len(parts) == 2 and parts[0] != "max":
            try:
                return int(parts[0]) / int(parts[1])
            except (ValueError, ZeroDivisionError):
                pass
    quota = _read("/sys/fs/cgroup/cpu/cpu.cfs_quota_us")
    period = _read("/sys/fs/cgroup/cpu/cpu.cfs_period_us")
    if quota and period:
        try:
            q, p = int(quota), int(period)
            if q > 0 and p > 0:
                return q / p
        except ValueError:
            pass
    return None


def cgroup_memory_limit() -> int | None:
    raw = _read("/sys/fs/cgroup/memory.max")
    if raw and raw != "max":
        try:
            return int(raw)
        except ValueError:
            pass
    raw_v1 = _read("/sys/fs/cgroup/memory/memory.limit_in_bytes")
    if raw_v1:
        try:
            val = int(raw_v1)
            if 0 < val < (1 << 60):
                return val
        except ValueError:
            pass
    return None


def cgroup_memory_stat() -> dict[str, int]:
    """Liest cgroup memory.stat (v2/v1) – trennt echten Heap (`anon`) vom freigebaren Page-Cache (`file`)."""
    out: dict[str, int] = {}
    txt = _read("/sys/fs/cgroup/memory.stat")
    if txt:
        for line in txt.splitlines():
            k, _, v = line.partition(" ")
            if k in {"anon", "file", "inactive_file", "active_file", "slab", "sock", "kernel_stack", "pagetables", "shmem"}:
                try:
                    out[k] = int(v)
                except ValueError:
                    continue
        return out
    # cgroup v1 Fallback
    txt_v1 = _read("/sys/fs/cgroup/memory/memory.stat")
    if txt_v1:
        for line in txt_v1.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0] in {"total_rss", "total_cache", "rss", "cache"}:
                try:
                    key = "anon" if "rss" in parts[0] else "file"
                    out[key] = max(out.get(key, 0), int(parts[1]))
                except ValueError:
                    pass
    return out


def memory_breakdown() -> dict[str, Any]:
    """Container-Gedächtnis sauber getrennt: Heap (`anon`) vs. Page-Cache (`file`, vom Kernel freigebbar)."""
    host_total = psutil.virtual_memory().total
    limit = cgroup_memory_limit()
    eff_limit = min(host_total, limit) if limit else host_total

    cur_raw = _read("/sys/fs/cgroup/memory.current")
    stats = cgroup_memory_stat()
    if cur_raw and cur_raw.isdigit():
        total_used = int(cur_raw)
    else:
        total_used = int(stats.get("anon", 0)) + int(stats.get("file", 0)) or psutil.virtual_memory().used

    anon = int(stats.get("anon", 0))
    file_cache = int(stats.get("file", 0))
    shmem = int(stats.get("shmem", 0))
    slab = int(stats.get("slab", 0))
    if not stats:
        anon = max(0, total_used - file_cache)
    # frei innerhalb des cgroup-Limits (NICHT Host-available, das zählt fremde Container-Caches!)
    cgroup_free = max(0, eff_limit - total_used)
    reclaimable = max(0, file_cache - shmem)
    hard_free = max(0, eff_limit - (anon + slab + shmem))
    return {
        "total_used_bytes": total_used,
        "limit_bytes": eff_limit,
        "anon_bytes": anon,
        "file_cache_bytes": file_cache,
        "shmem_bytes": shmem,
        "slab_bytes": slab,
        "reclaimable_cache_bytes": reclaimable,
        "cgroup_free_bytes": cgroup_free,
        "hard_free_bytes": hard_free,
        "anon_gib": round(anon / (1024**3), 2),
        "file_cache_gib": round(file_cache / (1024**3), 2),
        "limit_gib": round(eff_limit / (1024**3), 2),
        "pct_of_limit": round(min(100.0, total_used / max(1, eff_limit) * 100.0), 1),
        "anon_pct_of_limit": round(min(100.0, anon / max(1, eff_limit) * 100.0), 1),
    }


def effective_cpus() -> int:
    try:
        affinity = len(os.sched_getaffinity(0))
    except AttributeError:
        affinity = os.cpu_count() or 1
    quota = cgroup_cpu_quota()
    eff = min(float(affinity), quota) if quota else float(affinity)
    return max(1, int(math.floor(eff)))


def effective_ram_bytes() -> int:
    host = psutil.virtual_memory().total
    limit = cgroup_memory_limit()
    return min(host, limit) if limit else host


def available_container_ram_bytes(include_reclaimable: bool = False) -> int:
    """Tatsächlich freies RAM innerhalb des cgroup-Limits.

    `include_reclaimable=False` = konservativ ohne Page-Cache; `True` = inkl. freigebarem Datei-Cache.
    """
    mb = memory_breakdown()
    if include_reclaimable:
        return int(mb["cgroup_free_bytes"] + mb["reclaimable_cache_bytes"] * 0.8)
    return int(mb["hard_free_bytes"])


def cpu_model_name() -> str:
    global CPU_MODEL
    if CPU_MODEL is not None:
        return CPU_MODEL
    text = _read("/proc/cpuinfo") or ""
    for line in text.splitlines():
        if line.lower().startswith("model name") and ":" in line:
            CPU_MODEL = line.split(":", 1)[1].strip()
            return CPU_MODEL
    CPU_MODEL = "CPU"
    return CPU_MODEL


def is_zerogpu() -> bool:
    return get_config().zerogpu


def gpu_size() -> str:
    return get_config().gpu_size


def runtime_mode() -> str:
    """'zerogpu' (metered) | 'dedicated-gpu' (flat) | 'cpu' (flat)."""
    cfg = get_config()
    flavor = cfg.space_flavor.lower()
    if cfg.zerogpu or flavor.startswith("zero"):
        return "zerogpu"
    if flavor.startswith("cpu"):
        return "cpu"
    if gpu_devices():
        return "dedicated-gpu"
    if flavor and flavor not in {"local", "local-docker"} and not flavor.startswith("zero"):
        return "dedicated-gpu" if any(k in flavor for k in ("t4", "a10", "l4", "a100", "h100", "h200", "l40")) else "cpu"
    return "dedicated-gpu" if gpu_devices() else "cpu"


def gpu_requires_double_lock() -> bool:
    forced = get_config().require_gpu_confirm
    if forced is not None:
        return forced
    return runtime_mode() == "zerogpu"


def gpu_devices(force_refresh: bool = False) -> list[dict[str, Any]]:
    if not force_refresh and (time.monotonic() - _GPU_CACHE["ts"]) < 5.0:
        return _GPU_CACHE["data"]
    devices: list[dict[str, Any]] = []
    if shutil.which("nvidia-smi"):
        try:
            out = subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=index,name,memory.total,memory.used,utilization.gpu,temperature.gpu",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=2.5,
                check=False,
                env={"PATH": os.defpath},
            )
            if out.returncode == 0:
                for line in out.stdout.strip().splitlines():
                    parts = [p.strip() for p in line.split(",")]
                    if len(parts) >= 6:
                        devices.append(
                            {
                                "index": int(parts[0]),
                                "name": parts[1],
                                "vram_total_mib": int(parts[2]),
                                "vram_used_mib": int(parts[3]),
                                "util_pct": int(parts[4]),
                                "temp_c": int(parts[5]),
                            }
                        )
        except Exception:  # noqa: BLE001 – auf ZeroGPU außerhalb GPU-Task keine reale GPU gemountet
            devices = []
    _GPU_CACHE["ts"] = time.monotonic()
    _GPU_CACHE["data"] = devices
    return devices


def apply_thread_limits(env: dict[str, str] | None = None) -> dict[str, str]:
    """Setzt Thread-Limits strikt auf cgroup-vCPUs (Opt-out via AGENT_FORCE_THREAD_LIMITS=0).

    Wird auf ein bereits allowlistetes Env angewendet; kopiert NICHT mehr pauschal os.environ,
    außer wenn explizit ein leeres Basis-Dict ohne Sicherheitskontext übergeben wird.
    """
    cfg = get_config()
    n = str(effective_cpus())
    if env is None:
        base: dict[str, str] = {k: os.environ[k] for k in SAFE_ENV_KEYS if k in os.environ}
        base.setdefault("PATH", os.defpath)
    else:
        base = dict(env)
    for var in THREAD_ENV_VARS:
        if cfg.force_thread_limits or var not in base:
            base[var] = n
    base["AGENT_EFFECTIVE_CPUS"] = n
    return base


def build_child_env(
    *,
    actor_id: str,
    job_dir: str | Path,
    task_kind: str,
    home_dir: str | Path,
    tmp_dir: str | Path,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    """Baut eine strikte Allowlist-Umgebung für Subprozesse – 0 Secrets, eigenes HOME/TMPDIR.

    Selbst wenn User-Code `env` oder `/proc/self/environ` liest, findet er nur diese Werte.
    """
    env: dict[str, str] = {k: os.environ[k] for k in SAFE_ENV_KEYS if k in os.environ}
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    env["HOME"] = str(home_dir)
    env["TMPDIR"] = str(tmp_dir)
    env["TMP"] = str(tmp_dir)
    env["TEMP"] = str(tmp_dir)
    env["XDG_CACHE_HOME"] = str(Path(home_dir) / ".cache")
    env["XDG_CONFIG_HOME"] = str(Path(home_dir) / ".config")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    env["HF_HUB_DISABLE_TELEMETRY"] = "1"
    env["AGENT_ACTOR_ID"] = actor_id
    env["AGENT_JOB_DIR"] = str(job_dir)
    env["AGENT_TASK_KIND"] = task_kind
    if extra:
        for k, v in extra.items():
            if SENSITIVE_ENV_RE.search(k):
                raise ValueError(f"Secret-Variable '{k}' darf nicht in Kind-Env übergeben werden.")
            env[k] = str(v)
    return apply_thread_limits(env)


def redact_env(env: dict[str, str] | None = None) -> dict[str, str]:
    from runtime_config import scrub

    src = os.environ if env is None else env
    return {k: ("<redacted>" if SENSITIVE_ENV_RE.search(k) else scrub(v)) for k, v in sorted(src.items())}


def hardware_profile() -> dict[str, Any]:
    cfg = get_config()
    host_cpus = os.cpu_count() or 1
    host_ram = psutil.virtual_memory().total
    eff_cpus = effective_cpus()
    mb = memory_breakdown()
    eff_ram = int(mb["limit_bytes"])
    mode = runtime_mode()
    gpus = gpu_devices()
    return {
        "runtime_mode": mode,
        "gpu_billing": "metered" if mode == "zerogpu" else ("flat" if mode == "dedicated-gpu" else "none"),
        "gpu_double_lock_default": gpu_requires_double_lock(),
        "cpu_model": cpu_model_name(),
        "host": {
            "cpus": host_cpus,
            "ram_bytes": host_ram,
            "ram_gb": round(host_ram / 1e9, 1),
            "ram_gib": round(host_ram / (1024**3), 1),
        },
        "container": {
            "cpus": eff_cpus,
            "cpu_quota_raw": cgroup_cpu_quota(),
            "cpu_max_file": _read("/sys/fs/cgroup/cpu.max"),
            "ram_bytes": eff_ram,
            "ram_gb": round(eff_ram / 1e9, 1),
            "ram_gib": round(eff_ram / (1024**3), 1),
            "memory_max_file": _read("/sys/fs/cgroup/memory.max"),
            "anon_ram_bytes": mb["anon_bytes"],
            "file_cache_bytes": mb["file_cache_bytes"],
            "available_ram_bytes": mb["hard_free_bytes"],
            "cgroup_limited": eff_cpus < host_cpus or eff_ram < host_ram * 0.98,
            "disk_quota_gb": cfg.space_disk_gb,
        },
        "gpus_visible_now": gpus,
        "space_flavor": cfg.space_flavor,
        "zero_gpu_slice": ("large (half GPU, 48 GB, 1x)" if cfg.gpu_size == "large" else "xlarge (full GPU, 96 GB, 2x)") if mode == "zerogpu" else None,
        "debug_mode": cfg.debug_mode,
    }


def snapshot() -> dict[str, Any]:
    """Kompakte Felder für Health/Logs (secret-frei, ohne interne Cache-Pfade für Gäste)."""
    hw = hardware_profile()
    mb = memory_breakdown()
    return {
        "runtime_mode": hw["runtime_mode"],
        "cpu_model": hw["cpu_model"],
        "host_cpu_count": hw["host"]["cpus"],
        "effective_cpus": hw["container"]["cpus"],
        "cgroup_cpu_max": hw["container"]["cpu_max_file"],
        "host_ram_total_gb": hw["host"]["ram_gb"],
        "effective_ram_gb": hw["container"]["ram_gb"],
        "effective_ram_gib": hw["container"]["ram_gib"],
        "cgroup_memory_max": hw["container"]["memory_max_file"],
        "cgroup_limited": hw["container"]["cgroup_limited"],
        "ram_anon_gib": mb["anon_gib"],
        "ram_file_cache_gib": mb["file_cache_gib"],
        "ram_available_gib": round(mb["hard_free_bytes"] / (1024**3), 2),
        "space_disk_quota_gb": hw["container"]["disk_quota_gb"],
        "overlay_free_gb": round(psutil.disk_usage("/").free / 1e9, 1),
        "space_flavor": hw["space_flavor"],
        "gpus_visible_now": hw["gpus_visible_now"],
        "debug_mode": hw["debug_mode"],
    }
