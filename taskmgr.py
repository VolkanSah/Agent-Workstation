"""Task-Manager: Kategorisierte Prozesse (System/App/Tools/AI), Heap-vs-Cache-RAM, Instanz-PSS & sicheres Killen.

Reine CPU-/Procfs-Abfragen (0 GPU-Kosten). CPU-% wird beim Modulstart einmal vorgemessen (kein kaltes `0%`).
"""
from __future__ import annotations

import html
import os
import time
from pathlib import Path
from typing import Any

import psutil

from i18n import tr
from limits import effective_cpus, gpu_devices, hardware_profile, memory_breakdown
from runtime_config import Actor, get_config, scrub

_LAST_CPU_SAMPLE: dict[str, float] = {}
_PROC_TIMES: dict[int, tuple[float, float]] = {}
_LAST_ROWS: list[dict[str, Any]] = []

PROTECTED_NAMES = {"hf-mount", "s3fs", "goofys", "sshfs", "rclone", "systemd", "sshd", "tailscaled", "containerd", "dockerd"}
PROTECTED_CMD_MARKERS = ("hf-mount", "s3fs ", "goofys ", "sshfs ", "rclone mount", "rclone cmount")
SYSTEM_NAMES = {"python"}  # PID 1 (Space-Init) heißt auf HF 'python'
AI_TASK_KINDS = {"generate_image", "run_gpu", "blender_gpu", "model_preload", "ai_inference"}
AI_NAME_HINTS = ("pt_main_thread", "python", "llama", "ollama", "vllm", "comfy")
TOOL_NAMES = {"blender", "ffmpeg", "ffprobe", "xz", "zstd", "tar", "convert", "magick", "bash", "sh", "node", "git"}

PROC_HEADER_KEYS = [
    "col_pid",
    "col_cat",
    "col_name",
    "col_cpu",
    "col_pss",
    "col_threads",
    "col_pstate",
    "col_elapsed",
    "col_actor",
    "col_job",
    "col_prot",
    "col_cmd",
]
CATEGORY_ORDER = {"ai": 0, "tools": 1, "app": 2, "system": 3}
CATEGORY_I18N = {"system": "cat_system", "app": "cat_app", "tools": "cat_tools", "ai": "cat_ai"}


def _read(path: str) -> str | None:
    try:
        return Path(path).read_text("utf-8").strip()
    except OSError:
        return None


def _cgroup_cpu_usage_and_throttle() -> tuple[int | None, dict[str, int]]:
    stat_raw = _read("/sys/fs/cgroup/cpu.stat")
    if stat_raw:
        stats: dict[str, int] = {}
        for line in stat_raw.splitlines():
            k, _, v = line.partition(" ")
            if v.isdigit():
                stats[k] = int(v)
        return stats.get("usage_usec"), stats
    v1 = _read("/sys/fs/cgroup/cpuacct/cpuacct.usage")
    if v1 and v1.isdigit():
        return int(v1) // 1000, {}
    return None, {}


def fmt_pct(pct: float) -> str:
    p = max(0.0, float(pct))
    if p <= 0.0:
        return "0%"
    if p < 1.0:
        return "<1%"
    if p < 10.0:
        return f"{p:.1f}%"
    return f"{p:.0f}%"


def container_metrics() -> dict[str, Any]:
    now = time.monotonic()
    cpus = effective_cpus()
    usage_usec, cstats = _cgroup_cpu_usage_and_throttle()
    host_cpu_pct = psutil.cpu_percent(interval=None)
    if usage_usec is not None:
        if _LAST_CPU_SAMPLE:
            dt = max(1e-4, now - _LAST_CPU_SAMPLE["ts"])
            du = max(0, usage_usec - _LAST_CPU_SAMPLE["usage"])
            if dt >= 0.05:
                cpu_pct = min(100.0, (du / 1e6) / (dt * cpus) * 100.0)
            else:
                cpu_pct = min(100.0, host_cpu_pct * (os.cpu_count() or cpus) / cpus)
        else:
            cpu_pct = min(100.0, host_cpu_pct * (os.cpu_count() or cpus) / cpus)
        _LAST_CPU_SAMPLE["ts"] = now
        _LAST_CPU_SAMPLE["usage"] = float(usage_usec)
    else:
        cpu_pct = host_cpu_pct

    mb = memory_breakdown()
    load1, load5, load15 = os.getloadavg() if hasattr(os, "getloadavg") else (0.0, 0.0, 0.0)
    disk = psutil.disk_usage(get_config().work_dir if Path(get_config().work_dir).exists() else "/tmp")
    return {
        "cpu_pct": round(cpu_pct, 1),
        "host_cpu_pct": round(host_cpu_pct, 1),
        "effective_cpus": cpus,
        "nr_throttled": cstats.get("nr_throttled", 0),
        "throttled_sec_total": round(cstats.get("throttled_usec", 0) / 1e6, 2),
        "mem": mb,
        # Rückwärtskompatible Flachfelder für bisherige Clients:
        "mem_used_bytes": mb["total_used_bytes"],
        "mem_anon_bytes": mb["anon_bytes"],
        "mem_file_bytes": mb["file_cache_bytes"],
        "mem_limit_bytes": mb["limit_bytes"],
        "mem_pct": mb["pct_of_limit"],
        "tmp_used_gb": round(disk.used / 1e9, 1),
        "tmp_free_gb": round(disk.free / 1e9, 1),
        "loadavg": [round(load1, 2), round(load5, 2), round(load15, 2)],
        "gpus": gpu_devices(),
    }


def _is_protected_process(name: str, cmd: str) -> bool:
    n = (name or "").lower()
    c = (cmd or "").lower()
    if n == "rclone" and "mount" not in c and "cmount" not in c:
        return False  # ein manueller `rclone copy` ist kein Mount-Daemon
    if n in PROTECTED_NAMES:
        return True
    return any(marker in c for marker in PROTECTED_CMD_MARKERS)


def _server_pids() -> set[int]:
    pids = {1, os.getpid()}
    try:
        for parent in psutil.Process(os.getpid()).parents():
            pids.add(parent.pid)
    except Exception:  # noqa: BLE001
        pass
    return pids


def protected_pids() -> set[int]:
    pids = _server_pids()
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            cmd_list = p.info.get("cmdline") or []
            if _is_protected_process(p.info.get("name") or "", " ".join(cmd_list)):
                pids.add(p.pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return pids


def active_job_dirs() -> set[str]:
    found: set[str] = set()
    for p in psutil.process_iter(["environ"]):
        try:
            jd = p.environ().get("AGENT_JOB_DIR")
            if jd:
                found.add(str(Path(jd).resolve()))
        except Exception:  # noqa: BLE001
            continue
    return found


def _classify(pid: int, name: str, task_kind: str, job_dir: str, server_set: set[int], prot_set: set[int]) -> str:
    n = (name or "").lower()
    if pid == 1 or (pid in prot_set and pid not in server_set and not job_dir) or (n in SYSTEM_NAMES and pid == 1):
        return "system"
    if task_kind in AI_TASK_KINDS:
        return "ai"
    if job_dir or n in {"blender", "ffmpeg", "ffprobe", "xz", "zstd", "tar"}:
        return "tools"
    if pid in server_set:
        return "app"
    if task_kind:
        return "tools"
    if n in {"sshd", "bash", "sh", "sleep"} and pid not in server_set:
        return "system"
    return "app"


def _pss_rss_kb(p: psutil.Process) -> tuple[int, int]:
    try:
        mi = p.memory_full_info()
        pss = getattr(mi, "pss", 0) or getattr(mi, "rss", 0)
        return int(pss // 1024), int(mi.rss // 1024)
    except Exception:  # noqa: BLE001
        try:
            rss = p.memory_info().rss // 1024
            return int(rss), int(rss)
        except Exception:  # noqa: BLE001
            return 0, 0


def collect_processes() -> list[dict[str, Any]]:
    now = time.monotonic()
    wall_now = time.time()
    cpus = effective_cpus()
    server_set = _server_pids()
    prot_set = protected_pids()
    live_pids: set[int] = set()
    records: list[dict[str, Any]] = []

    for p in psutil.process_iter():
        try:
            pid = p.pid
            if pid == 0:
                continue
            live_pids.add(pid)
            with p.oneshot():
                name = p.name()
                cmd_list = p.cmdline()
                cmd = scrub(" ".join(cmd_list)[:140]) if cmd_list else f"[{name}]"
                env: dict[str, str] = {}
                try:
                    env = p.environ()
                except Exception:  # noqa: BLE001
                    pass
                job_dir = env.get("AGENT_JOB_DIR", "")
                task_kind = env.get("AGENT_TASK_KIND", "")
                actor_id = env.get("AGENT_ACTOR_ID") or ("system" if pid == 1 else ("server" if pid in server_set else "other"))
                cat = _classify(pid, name, task_kind, job_dir, server_set, prot_set)

                ct = p.cpu_times()
                cpu_sum = ct.user + ct.system
                prev = _PROC_TIMES.get(pid)
                if prev and now > prev[0]:
                    cpu_pct = min(100.0 * cpus, max(0.0, (cpu_sum - prev[1]) / (now - prev[0]) / cpus * 100.0))
                else:
                    cpu_pct = 0.0
                _PROC_TIMES[pid] = (now, cpu_sum)

                pss_kb, rss_kb = _pss_rss_kb(p)
                threads = p.num_threads()
                records.append(
                    {
                        "pid": pid,
                        "category": cat,
                        "name": name[:24],
                        "cpu_pct": round(cpu_pct, 1),
                        "pss_mb": round(pss_kb / 1024.0, 1),
                        "rss_mb": round(rss_kb / 1024.0, 1),
                        "threads": threads,
                        "status": p.status(),
                        "elapsed_s": max(0, int(wall_now - p.create_time())),
                        "actor": actor_id,
                        "protected": pid in prot_set,
                        "job": Path(job_dir).name if job_dir else (task_kind or "—"),
                        "cmd": cmd,
                        "task_kind": task_kind,
                    }
                )
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    for dead in set(_PROC_TIMES) - live_pids:
        _PROC_TIMES.pop(dead, None)
    return records


def process_rows(
    only_workloads: bool = False,
    sort_by: str = "cpu",
    limit: int = 40,
    category: str = "all",
    lang: str = "de",
    actor: Actor | None = None,
) -> list[list[Any]]:
    global _LAST_ROWS
    recs = collect_processes()
    if actor is not None and not actor.is_owner:
        # Gäste sehen keine fremden Prozesse, keine Pfade/Cmdlines des Owners
        recs = [r for r in recs if r["actor"] == actor.actor_id]
    if only_workloads:
        recs = [r for r in recs if r["task_kind"] or r["name"].lower() in {"blender", "ffmpeg"}]
    if category in CATEGORY_ORDER:
        recs = [r for r in recs if r["category"] == category]

    if sort_by == "mem":
        recs.sort(key=lambda r: (CATEGORY_ORDER.get(r["category"], 9), -r["pss_mb"], -r["cpu_pct"]))
    elif sort_by == "category":
        recs.sort(key=lambda r: (CATEGORY_ORDER.get(r["category"], 9), -r["cpu_pct"], -r["pss_mb"]))
    else:
        recs.sort(key=lambda r: (CATEGORY_ORDER.get(r["category"], 9), -r["cpu_pct"], -r["pss_mb"]))

    recs = recs[: max(1, min(200, int(limit)))]
    _LAST_ROWS = recs
    is_owner = actor is None or actor.is_owner
    show_cmd = is_owner and (get_config().debug_mode in {"true", "dev"})
    rows: list[list[Any]] = []
    for r in recs:
        cmd_txt = r["cmd"] if show_cmd else ("[verborgen / hidden – SPACE_DEBUG_MODE=false]" if is_owner else "—")
        rows.append(
            [
                r["pid"],
                tr(CATEGORY_I18N.get(r["category"], "cat_app"), lang),
                r["name"],
                r["cpu_pct"],
                r["pss_mb"],
                r["threads"],
                tr(f"pstate_{r['status']}", lang) if r["status"] in {"running", "sleeping", "zombie", "stopped", "disk-sleep", "idle"} else r["status"],
                f"{r['elapsed_s'] // 60}m{r['elapsed_s'] % 60:02d}s",
                r["actor"],
                r["job"],
                tr("yes_short", lang) if r["protected"] else "",
                cmd_txt,
            ]
        )
    return rows


def pid_for_selected_row(index: Any, actor: Actor | None = None) -> int | None:
    if isinstance(index, (list, tuple)) and index:
        row_idx = int(index[0])
    elif isinstance(index, (int, float)):
        row_idx = int(index)
    else:
        return None
    if 0 <= row_idx < len(_LAST_ROWS):
        rec = _LAST_ROWS[row_idx]
        if actor is not None and not actor.is_owner and rec["actor"] != actor.actor_id:
            return None
        return int(rec["pid"])
    return None


def active_workload_count() -> int:
    return sum(1 for r in collect_processes() if r["task_kind"] or r["name"].lower() in {"blender", "ffmpeg"})


def instance_summary() -> list[dict[str, Any]]:
    """Aggregiert laufende Workload-Prozesse nach `AGENT_ACTOR_ID` (PSS statt RSS gegen Doppelzählung)."""
    agg: dict[str, dict[str, Any]] = {}
    for r in collect_processes():
        aid = r["actor"]
        if aid in {"system", "server", "other"} and not r["task_kind"]:
            continue
        slot = agg.setdefault(
            aid,
            {"actor": aid, "processes": 0, "pss_mb": 0.0, "cpu_pct": 0.0, "jobs": set(), "categories": set()},
        )
        slot["processes"] += 1
        slot["pss_mb"] += r["pss_mb"]
        slot["cpu_pct"] += r["cpu_pct"]
        if r["job"] and r["job"] != "—":
            slot["jobs"].add(r["job"])
        slot["categories"].add(r["category"])
    out: list[dict[str, Any]] = []
    for slot in agg.values():
        out.append(
            {
                "actor": slot["actor"],
                "processes": slot["processes"],
                "pss_gib": round(slot["pss_mb"] / 1024.0, 2),
                "cpu_pct": round(slot["cpu_pct"], 1),
                "active_jobs": sorted(slot["jobs"])[:4],
                "categories": sorted(slot["categories"]),
            }
        )
    out.sort(key=lambda x: (x["actor"] != "owner", -x["pss_gib"]))
    return out


def kill_process(
    pid: int,
    signal_name: str = "SIGTERM",
    confirm_kill: bool = False,
    lang: str = "de",
    actor: Actor | None = None,
) -> str:
    if not confirm_kill:
        return tr("kill_need_confirm", lang)
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return tr("kill_invalid_pid", lang)
    if pid <= 1 or pid in protected_pids():
        return tr("kill_protected", lang, pid=pid)
    try:
        proc = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return tr("kill_gone", lang, pid=pid)
    except psutil.AccessDenied:
        return tr("kill_denied", lang, pid=pid)

    if actor is not None and not actor.can_admin:
        try:
            p_actor = proc.environ().get("AGENT_ACTOR_ID", "")
        except Exception:  # noqa: BLE001
            p_actor = ""
        if not p_actor or p_actor != actor.actor_id or not get_config().guest_can_execute:
            return tr("kill_denied", lang, pid=pid)

    try:
        name = proc.name()
        targets = list(reversed(proc.children(recursive=True))) + [proc]
        force = str(signal_name).upper() == "SIGKILL"
        # Falls Prozess eigene Prozessgruppenführer ist: ganze Gruppe beenden (inkl. Enkel in Sub-Shells)
        import signal as _sig

        try:
            if os.getpgid(pid) == pid:
                os.killpg(pid, _sig.SIGKILL if force else _sig.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        for t in targets:
            try:
                t.kill() if force else t.terminate()
            except psutil.NoSuchProcess:
                pass
        _, alive = psutil.wait_procs(targets, timeout=3.0)
        if alive and not force:
            return tr("kill_still_alive", lang, pid=pid, name=name)
        if alive:
            for t in alive:
                try:
                    t.kill()
                except psutil.NoSuchProcess:
                    pass
            _, alive = psutil.wait_procs(alive, timeout=2.0)
            if alive:
                return tr("kill_still_alive", lang, pid=pid, name=name)
        n_child = len(targets) - 1
        child_txt = (f" (+{n_child} {'Kindprozesse' if lang == 'de' else 'children'})") if n_child > 0 else ""
        return tr("kill_ok", lang, sig="SIGKILL" if force else "SIGTERM", pid=pid, name=name, children=child_txt)
    except psutil.NoSuchProcess:
        return tr("kill_gone", lang, pid=pid)
    except psutil.AccessDenied:
        return tr("kill_denied", lang, pid=pid)


# ============================================================================
# HTML-Rendering – schmale 1-Zeilen-Statusleiste (KEINE doppelten Meter!) + Karten im Taskmanager
# ============================================================================
def _esc(v: Any) -> str:
    return html.escape(str(v))


def _bar(pct: float, color: str = "#3b82f6", height: int = 7) -> str:
    pct = max(0.0, min(100.0, float(pct)))
    return (
        f'<div class="tm-track" style="height:{height}px">'
        f'<div class="tm-fill" style="width:{pct:.1f}%;background:{color}"></div></div>'
    )


def _pill(text: str, kind: str = "ok") -> str:
    return f'<span class="tm-pill tm-{kind}"><span class="tm-dot"></span>{_esc(text)}</span>'


def header_html(
    lang: str,
    session_unlock: bool,
    gpu_env_disabled: bool,
    double_lock_required: bool,
    mount_active: bool,
    mount_path: str,
    blender_bin: str | None,
    loaded_models: list[str],
    actor: Actor | None = None,
    public_ok: bool = False,
    public_dedicated: bool = False,
) -> str:
    """Schmale Status-Pills für die Kopfzeile – CPU/RAM-Balken existieren NUR im Taskmanager."""
    procs = active_workload_count()
    hw = hardware_profile()
    mode = hw["runtime_mode"]
    act = actor or Actor("owner", "owner", "owner", "home/owner", True, True, True, True)

    if gpu_env_disabled:
        gpu_pill = _pill(tr("pill_gpu_disabled", lang), "muted")
    elif mode == "zerogpu":
        gpu_pill = _pill(tr("pill_gpu_armed", lang), "danger") if session_unlock else _pill(tr("pill_gpu_locked", lang), "ok")
    elif mode == "dedicated-gpu":
        gpu_pill = _pill(tr("pill_gpu_flat", lang), "info") if (session_unlock or not double_lock_required) else _pill(tr("pill_gpu_locked", lang), "ok")
    else:
        gpu_pill = _pill(tr("pill_cpu_only", lang), "muted")

    if act.is_owner:
        if mount_active and public_dedicated:
            mount_pill = _pill(tr("pill_two_buckets", lang), "ok")
        elif mount_active:
            mount_pill = _pill(tr("pill_bucket_fallback", lang) if not public_dedicated else "Bucket RW", "ok" if public_ok else "warn")
        else:
            mount_pill = _pill(tr("pill_no_mount", lang), "warn")
    else:
        mount_pill = _pill(tr("pill_public_ro", lang), "info")
    role_pill = _pill(f"{tr('role_label', lang)}: {act.role}", "info" if act.is_owner else "muted")
    models_txt = f" · {len(loaded_models)} {tr('models_short', lang)}" if (loaded_models and act.is_owner) else ""
    busy_pill = _pill(f"{procs} {tr('active_short', lang)}{models_txt}", "info" if procs else "muted")
    return f'<div class="tm-bar"><div class="tm-pills">{role_pill}{gpu_pill}{mount_pill}{busy_pill}</div></div>'


def instances_html(lang: str, actor: Actor | None = None) -> str:
    cfg = get_config()
    if actor is None or not actor.can_view_instances or not cfg.show_user_instances:
        return ""
    rows = instance_summary()
    if not rows:
        body = f'<div class="tm-muted">{_esc(tr("instances_empty", lang))}</div>'
    else:
        trs = "".join(
            "<tr>"
            f"<td><code>{_esc(r['actor'])}</code></td>"
            f"<td>{r['processes']}</td>"
            f"<td><b>{r['pss_gib']:.2f} GiB</b></td>"
            f"<td>{_esc(fmt_pct(r['cpu_pct']))}</td>"
            f"<td>{_esc(', '.join(r['categories']))}</td>"
            f"<td class='tm-wrap'>{_esc(', '.join(r['active_jobs']) or '—')}</td>"
            "</tr>"
            for r in rows
        )
        body = (
            '<table class="tm-table"><thead><tr>'
            f"<th>{_esc(tr('inst_actor', lang))}</th><th>{_esc(tr('inst_procs', lang))}</th>"
            f"<th>PSS</th><th>CPU</th><th>{_esc(tr('inst_cats', lang))}</th><th>{_esc(tr('inst_jobs', lang))}</th>"
            f"</tr></thead><tbody>{trs}</tbody></table>"
        )
    dev_note = (
        f'<div class="tm-muted">[dev] SPACE_DEBUG_MODE=dev · SHOW_USER_INSTANCE_IN_UI=true · {len(rows)} {tr("inst_count", lang)}</div>'
        if cfg.is_dev else ""
    )
    return f'<div class="tm-card" style="margin:8px 0"><div class="tm-card-title">{_esc(tr("instances_title", lang))}</div>{body}{dev_note}</div>'


def hardware_html(lang: str, blender_bin: str | None, loaded_models: list[str], storage_status: dict[str, Any], actor: Actor | None = None) -> str:
    hw = hardware_profile()
    m = container_metrics()
    mb = m["mem"]
    host = hw["host"]
    cont = hw["container"]
    act = actor or Actor("owner", "owner", "owner", "home/owner", True, True, True, True)
    quota_gb = cont["disk_quota_gb"]
    disk_pct = min(100.0, (m["tmp_used_gb"] / quota_gb * 100.0)) if quota_gb else 0.0

    mode_labels = {"zerogpu": tr("mode_zerogpu", lang), "dedicated-gpu": tr("mode_dedicated", lang), "cpu": tr("mode_cpu", lang)}
    mode_txt = mode_labels.get(hw["runtime_mode"], hw["runtime_mode"])

    if m["gpus"] and act.is_owner:
        gpu_rows = "".join(
            f"<tr><td>GPU {g['index']}</td><td>{_esc(g['name'])}</td><td>{g['vram_used_mib']} / {g['vram_total_mib']} MiB</td><td>{g['util_pct']}% · {g['temp_c']}°C</td></tr>"
            for g in m["gpus"]
        )
        gpu_html = f'<table class="tm-table"><tbody>{gpu_rows}</tbody></table>'
    elif hw["runtime_mode"] == "zerogpu":
        slice_txt = hw["zero_gpu_slice"] if act.is_owner else "ZeroGPU (48 GB slice)"
        gpu_html = (
            f'<div class="tm-kv"><span>{tr("gpu_backend", lang)}</span><b>NVIDIA RTX PRO 6000 Blackwell</b></div>'
            f'<div class="tm-kv"><span>{tr("gpu_slice", lang)}</span><b>{_esc(slice_txt)}</b></div>'
            f'<div class="tm-muted">{tr("gpu_detached_note", lang)}</div>'
        )
    else:
        gpu_html = f'<div class="tm-muted">{tr("no_gpu_detected", lang)}</div>'

    cpu_color = "#ef4444" if m["cpu_pct"] > 85 else ("#f59e0b" if m["cpu_pct"] > 65 else "#3b82f6")
    anon_gib = mb["anon_gib"]
    cache_gib = mb["file_cache_gib"]
    limit_gib = mb["limit_gib"]
    anon_pct = mb["anon_pct_of_limit"]

    if act.is_owner:
        pub_loc = storage_status.get("public_mount_path") or storage_status.get("public_bucket_id") or "—"
        storage_extra = (
            f'<div class="tm-kv"><span>Private Mount</span><code>{_esc(storage_status.get("mount_path") or "API / local")}</code></div>'
            f'<div class="tm-kv"><span>Public Bucket</span><code>{_esc(pub_loc)} ({_esc(storage_status.get("public_mode") or "—")})</code></div>'
            f'<div class="tm-kv"><span>Mode</span><code>{_esc(get_config().debug_mode)}</code></div>'
            f'<div class="tm-kv"><span>Blender</span><code>{_esc(blender_bin or "—")}</code></div>'
            f'<div class="tm-kv"><span>{tr("loaded_models", lang)}</span><span class="tm-wrap">{_esc(", ".join(loaded_models) or "—")}</span></div>'
        )
        cache_row = f'<div class="tm-kv"><span>{tr("ram_cache_reclaimable", lang)}</span><b>{cache_gib:.2f} GiB</b></div>'
    else:
        host_rows = ""
        storage_extra = f'<div class="tm-kv"><span>{tr("role_label", lang)}</span><b>{_esc(act.role)}</b></div>'
        cache_row = ""

    return f"""
    <div class="tm-grid">
      <div class="tm-card">
        <div class="tm-card-title">CPU · {tr('usable_vs_host', lang)} · <b>{_esc(fmt_pct(m['cpu_pct']))}</b></div>
        {_bar(m['cpu_pct'], cpu_color)}
        <div class="tm-muted" style="margin-top:6px">{_esc(hw['cpu_model'] if act.is_owner else 'Container CPU')}</div>
        <div class="tm-kv"><span>{tr('usable_threads', lang)}</span><b>{cont['cpus']} vCPUs</b></div>
        {f'<div class="tm-kv"><span>{tr("host_threads", lang)}</span><b>{host["cpus"]} Threads</b></div>' if act.is_owner else ''}
        <div class="tm-kv"><span>Load (1/5/15m)</span><b>{m['loadavg'][0]} / {m['loadavg'][1]} / {m['loadavg'][2]}</b></div>
        {f'<div class="tm-kv"><span>Throttling</span><b>{m["nr_throttled"]}× · {m["throttled_sec_total"]:.1f}s</b></div>' if act.can_view_internals else ''}
      </div>
      <div class="tm-card">
        <div class="tm-card-title">RAM · {tr('ram_heap_title', lang)} · <b>{anon_gib:.2f} / {limit_gib:.1f} GiB</b> ({_esc(fmt_pct(anon_pct))})</div>
        {_bar(anon_pct, '#8b5cf6')}
        <div class="tm-kv" style="margin-top:6px"><span>{tr('ram_heap_anon', lang)}</span><b>{anon_gib:.2f} GiB</b></div>
        {cache_row}
        <div class="tm-kv"><span>{tr('usable_ram', lang)}</span><b>{limit_gib:.1f} GiB</b></div>
        {f'<div class="tm-kv"><span>{tr("host_ram", lang)}</span><b>{host["ram_gib"]:.1f} GiB</b></div>' if act.is_owner else ''}
        <div class="tm-muted">{tr('ram_heap_hint', lang)}</div>
      </div>
      <div class="tm-card">
        <div class="tm-card-title">GPU · {_esc(mode_txt)}</div>
        {gpu_html}
      </div>
      <div class="tm-card">
        <div class="tm-card-title">Storage &amp; Runtime</div>
        <div class="tm-kv"><span>Flavor</span><code>{_esc(hw['space_flavor'])}</code></div>
        <div class="tm-kv"><span>/tmp (ephemeral)</span><b>{m['tmp_free_gb']:.0f} GB {tr('free_short', lang)}</b></div>
        {_bar(disk_pct, '#10b981')}
        {storage_extra}
      </div>
    </div>
    """


TASKMGR_CSS = """
#app-header {
  position: sticky; top: 0; z-index: 900;
  background: color-mix(in srgb, var(--background-fill-primary) 95%, transparent);
  backdrop-filter: blur(10px);
  border-bottom: 1px solid var(--border-color-primary);
  padding: 4px 8px 4px 8px; margin-bottom: 6px;
}
#app-header .prose { margin: 0 !important; }
#app-topbar .form, #app-topbar .block { border: none !important; background: transparent !important; box-shadow: none !important; padding: 0 !important; }
#lang-switch { min-width: 118px !important; max-width: 130px; }
#lang-switch .wrap { display: flex; flex-direction: row; gap: 4px; }
#lang-switch label { padding: 2px 8px !important; font-size: 12px !important; min-height: 28px !important; }
#tm-accordion { max-height: 70vh; overflow-y: auto; }
#tm-accordion > .label-wrap { padding: 4px 6px !important; }
.tm-bar { display: flex; flex-wrap: wrap; gap: 4px 10px; align-items: center; justify-content: space-between; margin: 2px 0; font-family: var(--font, system-ui, sans-serif); }
.tm-pills { display: flex; flex-wrap: wrap; gap: 5px; align-items: center; }
.tm-pill { display: inline-flex; align-items: center; gap: 5px; font-size: 11px; font-weight: 600; padding: 2px 8px; border-radius: 999px; border: 1px solid var(--border-color-primary); background: var(--background-fill-secondary); color: var(--body-text-color); white-space: nowrap; }
.tm-dot { width: 6px; height: 6px; border-radius: 50%; display: inline-block; }
.tm-ok .tm-dot { background: #10b981; box-shadow: 0 0 6px #10b98188; }
.tm-info .tm-dot { background: #3b82f6; }
.tm-warn .tm-dot { background: #f59e0b; }
.tm-danger { border-color: #ef444466; background: #ef444414; }
.tm-danger .tm-dot { background: #ef4444; box-shadow: 0 0 6px #ef444488; }
.tm-muted .tm-dot { background: #9ca3af; }
.tm-track { width: 100%; background: var(--background-fill-primary); border-radius: 99px; overflow: hidden; border: 1px solid var(--border-color-primary); }
.tm-fill { height: 100%; border-radius: 99px; transition: width .45s ease; }
.tm-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 10px; margin: 6px 0 10px 0; font-size: 12px; }
.tm-card { border: 1px solid var(--border-color-primary); border-radius: 10px; padding: 10px 12px; background: var(--background-fill-secondary); }
.tm-card-title { font-weight: 700; font-size: 12.5px; margin-bottom: 6px; }
.tm-kv { display: flex; justify-content: space-between; gap: 8px; padding: 2px 0; }
.tm-kv span:first-child { color: var(--body-text-color-subdued); }
.tm-muted { color: var(--body-text-color-subdued); font-size: 11px; margin: 3px 0 2px 0; }
.tm-wrap { word-break: break-all; text-align: right; font-size: 11px; }
.tm-table { width: 100%; border-collapse: collapse; font-size: 11.5px; }
.tm-table th { text-align: left; padding: 4px; border-bottom: 1px solid var(--border-color-primary); color: var(--body-text-color-subdued); }
.tm-table td { padding: 4px; border-bottom: 1px solid var(--border-color-primary); }
.out-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(210px, 1fr)); gap: 10px; }
.out-card { border: 1px solid var(--border-color-primary); border-radius: 10px; padding: 8px; background: var(--background-fill-secondary); font-size: 11.5px; }
.out-card img { width: 100%; height: 130px; object-fit: cover; border-radius: 6px; background: var(--background-fill-primary); }
.job-trace { font-size: 12px; line-height: 1.5; }
.job-trace li { margin: 2px 0; }
"""

# Einmalige Vormessung beim Import -> erste UI-Anzeige hat bereits einen echten CPU-Baseline-Wert.
psutil.cpu_percent(interval=0.05)
container_metrics()
