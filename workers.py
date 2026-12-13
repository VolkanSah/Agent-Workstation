"""CPU-/GPU-Worker: Prozessgruppen-Runner, Blender-Lifecycle, Live-Log-Streams & ZeroGPU-Bursts.

- `spaces` ist außerhalb von HF optional (Identity-Fallback), `@spaces.GPU(..., size=gpu_size())`.
- Kindprozesse laufen in eigener Prozessgruppe mit Allowlist-Env (`build_child_env`) und Logdateien
  statt RAM-Pufferung. Timeout: SIGTERM an die Gruppe -> 5 s Grace -> SIGKILL an die Gruppe.
- Rückgaben aus `@spaces.GPU` bleiben picklbar & CPU-seitig (PIL Image / Dict), nie CUDA-Tensoren.
- Jeder Job führt einen nachvollziehbaren `workarounds`-Trace (DE/EN) und optionale Metriken (Opt-in).
"""
from __future__ import annotations

# Cache-Pfade VOR torch/diffusers/huggingface_hub (ZeroGPU ~/.cache ist read-only). Keine Secrets!
import os as _os

for _k, _v in {
    "HF_HOME": "/tmp/hf_home",
    "HF_HUB_CACHE": "/tmp/hf_home/hub",
    "HF_MODULES_CACHE": "/tmp/hf_modules",
    "MPLCONFIGDIR": "/tmp/matplotlib",
    "XDG_CACHE_HOME": "/tmp/xdg_cache",
}.items():
    _os.environ.setdefault(_k, _v)

import ast
import hashlib
import json
import os
import random
import re
import shutil
import signal
import subprocess
import tarfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable, Iterator

try:  # Punkt 6: außerhalb von HF Spaces kein harter ImportError
    import spaces  # type: ignore
except ImportError:  # pragma: no cover - lokale/Offline-Tests
    class _SpacesFallback:
        @staticmethod
        def GPU(*_args: Any, **_kwargs: Any) -> Callable[[Any], Any]:
            def _identity(fn: Any) -> Any:
                return fn

            return _identity

    spaces = _SpacesFallback()  # type: ignore

import psutil

from limits import build_child_env, effective_cpus, gpu_size, is_zerogpu, runtime_mode, snapshot
from hub_core.timing import phase_times
from jobregistry import register_job, update_job
from models import (
    check_image_filter,
    check_prompt_filter,
    get_cached_pipe,
    get_pipe_meta,
    inspect_model,
    loaded_model_ids,
    model_inference_lock,
    model_status,
    preload_image_model,
    unload_image_models,
)
from runtime_config import Actor, get_config, get_logger, get_secrets, scrub
from storage import (
    OWNER_ACTOR,
    can_persist_private,
    ensure_free_space,
    get_store,
    local_root,
    make_thumbnail,
    mount_root,
    safe_relpath,
    work_root,
)

log = get_logger("workers")

TAIL_CHARS = 14000
OUTPUT_LIMIT = 24  # konsistent für Gallery UND Upload (Punkt 23)
_BLENDER_INSTALL_LOCK = threading.Lock()
_BLENDER_PROBE_CACHE: dict[str, Any] = {"path": None, "ts": 0.0}


def _trace(code: str, de: str, en: str, **extra: Any) -> dict[str, Any]:
    return {"t": round(time.time(), 3), "code": code, "de": de, "en": en, **extra}


# ============================================================================
# System / Health (reine CPU-Funktion)
# ============================================================================
def system_info() -> dict[str, Any]:
    info = snapshot()
    info.update(
        {
            "zero_gpu_emulation": is_zerogpu(),
            "blender_bin": find_blender(),
            "blender_threads": effective_cpus(),
            "models": model_status(),
            "loaded_models": loaded_model_ids(),
            "runtime_mode": runtime_mode(),
            "work_dir": str(work_root()),
            "mount_dir": str(mount_root()),
            "server_config": get_config().as_public_dict(),
        }
    )
    return info


# ============================================================================
# Prozessgruppen-Runner mit Logdatei, Timeout-Eskalation & Opt-in-Metriken
# ============================================================================
def tail_file(path: Path, max_chars: int = TAIL_CHARS) -> str:
    try:
        if not path.is_file():
            return ""
        size = path.stat().st_size
        with open(path, "rb") as fh:
            if size > max_chars * 2:
                fh.seek(-max_chars * 2, os.SEEK_END)
            data = fh.read(max_chars * 2)
        return scrub(data.decode("utf-8", "replace")[-max_chars:])
    except OSError:
        return ""


def _signal_group(proc: subprocess.Popen[Any], sig: int) -> None:
    try:
        pgid = os.getpgid(proc.pid)
        if pgid != os.getpgrp():  # niemals eigene Server-Gruppe treffen
            os.killpg(pgid, sig)
            return
    except (ProcessLookupError, PermissionError, OSError):
        pass
    try:
        proc.send_signal(sig)
    except (ProcessLookupError, OSError):
        pass


def _living_group_pids(pgid: int) -> list[int]:
    """Alle noch LAUFENDEN (nicht-Zombie) Prozesse einer Prozessgruppe.

    Auf HF Spaces ist PID 1 kein vollwertiger Sub-Reaper: verwaiste Enkel können kurz als
    Zombie stehen bleiben (bereits tot, 0 CPU/RAM). Entscheidend ist, dass keiner mehr rechnet.
    """
    living: list[int] = []
    for p in psutil.process_iter(["pid", "status"]):
        try:
            if p.info.get("status") == psutil.STATUS_ZOMBIE:
                continue
            if os.getpgid(p.pid) == pgid:
                living.append(p.pid)
        except (ProcessLookupError, PermissionError, OSError, psutil.NoSuchProcess):
            continue
    return living


def _await_group_not_running(pgid: int, timeout_s: float) -> bool:
    deadline = time.monotonic() + max(0.0, timeout_s)
    while time.monotonic() < deadline:
        if not _living_group_pids(pgid):
            return True
        time.sleep(0.05)
    return not _living_group_pids(pgid)


def _group_sample(pid: int) -> tuple[float, float, float, int]:
    """(peak_rss_mb, peak_pss_mb, cpu_seconds, live_procs) eines Prozessbaums."""
    rss_mb = 0.0
    pss_mb = 0.0
    cpu_s = 0.0
    count = 0
    try:
        root = psutil.Process(pid)
        procs = [root, *root.children(recursive=True)]
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return 0.0, 0.0, 0.0, 0
    for p in procs:
        try:
            with p.oneshot():
                count += 1
                ct = p.cpu_times()
                cpu_s += ct.user + ct.system
                try:
                    mi = p.memory_full_info()
                    rss_mb += mi.rss / (1024**2)
                    pss_mb += (getattr(mi, "pss", mi.rss) or mi.rss) / (1024**2)
                except Exception:  # noqa: BLE001
                    rss_mb += p.memory_info().rss / (1024**2)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return rss_mb, pss_mb, cpu_s, count


class ManagedProcess:
    """Kapselt einen laufenden Subprozess mit Logdateien, Polling und sauberem Gruppen-Timeout."""

    def __init__(
        self,
        cmd: list[str],
        cwd: str,
        env: dict[str, str],
        timeout: int,
        log_dir: Path,
        collect_metrics: bool = False,
        trace: list[dict[str, Any]] | None = None,
        job_id: str | None = None,
    ) -> None:
        self.cmd = cmd
        self.timeout = max(1, int(timeout))
        self.collect_metrics = collect_metrics
        self.trace = trace if trace is not None else []
        self.stdout_path = log_dir / "stdout.log"
        self.stderr_path = log_dir / "stderr.log"
        self.t0 = time.perf_counter()
        self.timed_out = False
        self._out_fh = open(self.stdout_path, "wb")
        self._err_fh = open(self.stderr_path, "wb")
        try:
            self.proc: subprocess.Popen[Any] = subprocess.Popen(
                cmd,
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=self._out_fh,
                stderr=self._err_fh,
                start_new_session=True,
                close_fds=True,
            )
        except Exception:
            self._out_fh.close()
            self._err_fh.close()
            raise
        self.peak_rss_mb = 0.0
        self.peak_pss_mb = 0.0
        self.max_cpu_s = 0.0
        if job_id:
            # Registriert PID + PGID sofort in der Job-Registry -> Browser-Attach/Kill funktioniert ab Sekunde 0
            update_job(job_id, pid=self.proc.pid)
        try:
            # Prozessübergreifend lesbar (ZeroGPU @spaces.GPU läuft in einem geforkten Worker-Prozess!)
            pgid_now = os.getpgid(self.proc.pid)
            (log_dir.parent / ".pgid").write_text(str(pgid_now), "ascii")
        except OSError:
            pass

    def poll_sample(self) -> bool:
        """Gibt True zurück, solange der Prozess läuft. Erzwingt Timeout per Gruppen-Signal."""
        running = self.proc.poll() is None
        if self.collect_metrics:
            rss, pss, cpu_s, _ = _group_sample(self.proc.pid)
            self.peak_rss_mb = max(self.peak_rss_mb, rss)
            self.peak_pss_mb = max(self.peak_pss_mb, pss)
            self.max_cpu_s = max(self.max_cpu_s, cpu_s)
        if running and (time.perf_counter() - self.t0) > self.timeout:
            self.timed_out = True
            try:
                pgid = os.getpgid(self.proc.pid)
            except (ProcessLookupError, OSError):
                pgid = self.proc.pid
            self.trace.append(
                _trace(
                    "timeout_sigterm_group",
                    f"Timeout ({self.timeout}s): SIGTERM an Prozessgruppe {pgid}",
                    f"Timeout ({self.timeout}s): sent SIGTERM to process group {pgid}",
                )
            )
            _signal_group(self.proc, signal.SIGTERM)
            group_gone = _await_group_not_running(pgid, 5.0)
            try:
                self.proc.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                group_gone = False
            if not group_gone:
                self.trace.append(
                    _trace(
                        "timeout_sigkill_group",
                        "Nach 5s Grace: SIGKILL an gesamte Prozessgruppe",
                        "After 5s grace: sent SIGKILL to entire process group",
                    )
                )
                try:
                    os.killpg(pgid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    _signal_group(self.proc, signal.SIGKILL)
                _await_group_not_running(pgid, 2.0)
                try:
                    self.proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    pass
            running = False
        return running

    def wait(self, poll_interval: float = 0.5) -> None:
        while self.poll_sample():
            time.sleep(poll_interval)

    def finish(self, requested_gpu_duration_s: int = 0) -> dict[str, Any]:
        if self.proc.poll() is None:
            self.wait(poll_interval=0.2)
        self._out_fh.flush()
        self._err_fh.flush()
        self._out_fh.close()
        self._err_fh.close()
        elapsed = round(time.perf_counter() - self.t0, 2)
        rc = 124 if self.timed_out else int(self.proc.returncode or 0)
        out: dict[str, Any] = {
            "returncode": rc,
            "timed_out": self.timed_out,
            "stdout": tail_file(self.stdout_path),
            "stderr": tail_file(self.stderr_path),
            "elapsed_seconds": elapsed,
            "requested_gpu_duration_s": requested_gpu_duration_s,
            "workarounds": self.trace,
        }
        if self.collect_metrics:
            out["metrics"] = {
                "peak_rss_mb": round(self.peak_rss_mb, 1),
                "peak_pss_mb": round(self.peak_pss_mb, 1),
                "cpu_seconds_total": round(self.max_cpu_s, 2),
                "wall_seconds": elapsed,
            }
        return out


# ============================================================================
# Bild-Generierung (FLUX / SDXL / Qwen-Image / Single-File + LoRAs)
# ============================================================================
def estimate_image_duration(
    model_id: str,
    prompt: str = "",
    negative_prompt: str = "",
    width: int = 1024,
    height: int = 1024,
    steps: int = 4,
    guidance: float = 0.0,
    seed: int = -1,
    num_frames: int = 1,
    *_: Any,
) -> int:
    megapixels = max(0.0625, (int(width) * int(height)) / (1024 * 1024))
    try:
        spec = inspect_model(model_id)
        is_video = spec.modality == "video"
        heavy = spec.family in {"flux", "qwen"}
    except Exception:  # noqa: BLE001 – dynamische Dauer-Funktion darf nie das Scheduling crashen
        is_video = any(k in model_id.lower() for k in ("wan", "video", "ltx", "cogvideo"))
        heavy = "flux" in model_id.lower() or "qwen" in model_id.lower()
    if is_video:
        frames = max(1, min(81, int(num_frames or 17)))
        est = 25.0 + float(steps) * 2.5 * megapixels * (frames / 17.0)
    elif heavy:
        per_step = 1.6 if ("schnell" in model_id.lower() or int(steps) <= 8) else 2.2
        est = 12.0 + (float(steps) * per_step * megapixels)
    else:
        est = 6.0 + (float(steps) * 0.5 * megapixels)
    return int(min(get_config().max_gpu_duration, max(15, round(est))))


@spaces.GPU(duration=estimate_image_duration, size=gpu_size())
def _gpu_infer(
    model_id: str,
    prompt: str,
    negative_prompt: str,
    width: int,
    height: int,
    steps: int,
    guidance: float,
    seed: int,
    num_frames: int = 1,
) -> dict[str, Any]:
    """Läuft im ZeroGPU-Worker. Gibt NUR CPU-Objekte zurück (PIL Poster + optionale Video-Frames)."""
    import torch

    pipe = get_cached_pipe(model_id)
    if pipe is None:
        raise RuntimeError(f"Modell '{model_id}' nicht im Hauptprozess vorgeladen – zuerst /preload_model (CPU) aufrufen.")
    pmeta = get_pipe_meta(model_id)
    t_transfer = time.perf_counter()
    # A backend startup placement can leave the pipe on ZeroGPU's emulated
    # CUDA device. Do not repeat an expensive transfer inside the allocation.
    # Verify the live device too: metadata alone is not a security or cache proof.
    already_cuda = str(getattr(pipe, "device", "")).startswith("cuda")
    if torch.cuda.is_available() and not already_cuda:
        pipe.to("cuda")
    vram_transfer_s = round(time.perf_counter() - t_transfer, 3)

    gen = torch.Generator(device="cpu").manual_seed(int(seed))
    kwargs: dict[str, Any] = {
        "prompt": prompt,
        "width": int(width),
        "height": int(height),
        "num_inference_steps": int(steps),
        "generator": gen,
    }
    modality = pmeta.get("modality", "image")
    family = pmeta.get("family", "generic")
    low = model_id.lower()
    if modality == "video":
        kwargs["num_frames"] = max(1, min(81, int(num_frames or 17)))
        if float(guidance) > 0:
            kwargs["guidance_scale"] = float(guidance)
        if negative_prompt:
            kwargs["negative_prompt"] = negative_prompt
    else:
        kwargs["guidance_scale"] = float(guidance)
        if family in {"sdxl", "sd15", "generic"} and "turbo" not in low and "lightning" not in low and negative_prompt:
            kwargs["negative_prompt"] = negative_prompt
        if family == "flux" and "schnell" not in low:
            kwargs["max_sequence_length"] = 512
        if family == "qwen" and float(guidance) <= 0:
            kwargs["true_cfg_scale"] = 1.0
            kwargs.pop("guidance_scale", None)

    t_inf = time.perf_counter()
    out = pipe(**kwargs)
    inference_s = round(time.perf_counter() - t_inf, 3)
    if modality == "video":
        frames = out.frames[0]  # Liste von PIL-Images (CPU)
        poster = frames[len(frames) // 2]
        return {"modality": "video", "poster": poster, "frames": frames, "vram_transfer_s": vram_transfer_s, "inference_s": inference_s}
    return {"modality": "image", "image": out.images[0], "vram_transfer_s": vram_transfer_s, "inference_s": inference_s}


def generate_image_job(
    job_dir: Path,
    model_id: str,
    prompt: str,
    negative_prompt: str,
    width: int,
    height: int,
    steps: int,
    guidance: float,
    seed: int,
    actor: Actor | None = None,
    loras: list[dict[str, Any]] | None = None,
    filter_name: str = "default",
    collect_metrics: bool = False,
    family_hint: str = "",
    num_frames: int = 1,
) -> tuple[Path, Path | None, dict[str, Any]]:
    """Gibt `(poster_png_path, mp4_path_or_None, meta)` zurück. `run_mode` = cold | warm | hot."""
    act = actor or OWNER_ACTOR
    trace: list[dict[str, Any]] = []
    t_all = time.perf_counter()
    check_prompt_filter(prompt, filter_name=filter_name)
    used_seed = int(seed) if int(seed) >= 0 else random.randint(0, 2**31 - 1)
    register_job(job_dir.name, act, "generate_image", title=f"{model_id} · {scrub(prompt)[:80]}", run_mode="cold")

    try:
        with model_inference_lock(model_id):
            t_preload = time.perf_counter()
            preload = preload_image_model(model_id, actor=act, loras=loras, family_hint=family_hint)
            preload_wall_s = round(time.perf_counter() - t_preload, 3)
            trace.extend(preload.get("workarounds", []))
            run_mode = preload.get("run_mode", "cold")
            update_job(job_dir.name, run_mode=run_mode, phase="inference", detail=f"{preload['pipeline_class']} auf GPU")
            requested_s = estimate_image_duration(model_id, prompt, negative_prompt, width, height, steps, guidance, used_seed, num_frames)

            t0 = time.perf_counter()
            infer = _gpu_infer(model_id, prompt, negative_prompt, int(width), int(height), int(steps), float(guidance), used_seed, int(num_frames))
            gpu_wall_s = round(time.perf_counter() - t0, 2)

        modality = infer["modality"]
        poster = infer["poster"] if modality == "video" else infer["image"]
        # Filter VOR Speicherung/Upload/Anzeige!
        check_image_filter(poster, filter_name=filter_name)

        poster_path = job_dir / f"poster_{used_seed}.png" if modality == "video" else job_dir / f"image_{used_seed}.png"
        poster.save(poster_path)
        make_thumbnail(poster_path, max_px=384)
        video_path: Path | None = None
        if modality == "video":
            video_path = job_dir / f"video_{used_seed}.mp4"
            from diffusers.utils import export_to_video

            export_to_video(infer["frames"], str(video_path), fps=16)
            del infer["frames"]
            trace.append(_trace("video_exported", f"{num_frames} Frames als MP4 exportiert", f"Exported {num_frames} frames as MP4"))

        meta: dict[str, Any] = {
            "job_id": job_dir.name,
            "model": model_id,
            "pipeline_class": preload["pipeline_class"],
            "modality": modality,
            "run_mode": run_mode,
            "seed": used_seed,
            "steps": int(steps),
            "size": f"{int(width)}x{int(height)}",
            "requested_gpu_duration_s": requested_s,
            "gpu_call_wall_s": gpu_wall_s,
            "phase_times": phase_times(gpu_wall_s=gpu_wall_s,
                                       transfer_s=infer.get("vram_transfer_s"),
                                       inference_s=infer.get("inference_s"),
                                       cpu_preload_s=preload_wall_s,
                                       requested_s=requested_s),
            "download_load_s": preload.get("download_load_s", 0.0),
            "vram_transfer_s": infer.get("vram_transfer_s"),
            "inference_s": infer.get("inference_s"),
            "duration_s": round(time.perf_counter() - t_all, 2),
            "workarounds": trace,
        }
        if collect_metrics:
            mi = psutil.Process().memory_full_info()
            meta["metrics"] = {"server_pss_after_mb": round((getattr(mi, "pss", mi.rss) or mi.rss) / (1024**2), 1), "wall_seconds": meta["duration_s"]}
        (job_dir / "meta.json").write_text(json.dumps({**meta, "prompt": scrub(prompt)}, indent=2, ensure_ascii=False), "utf-8")
        update_job(job_dir.name, status="finished", pct=100.0, phase="finished", meta={"modality": modality})
        return poster_path, video_path, meta
    except Exception:
        update_job(job_dir.name, status="error", phase="error")
        raise


# ============================================================================
# Blender Installation (Lock, Timeout, SHA256 gegen blender.org, xz -T<cpus>, atomarer Swap)
# ============================================================================
def _probe_blender(binary: str) -> bool:
    try:
        p = subprocess.run(
            [binary, "-b", "--version"],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
            env={"PATH": "/usr/bin:/bin", "HOME": "/tmp"},
        )
        return p.returncode == 0 and "Blender" in (p.stdout or "")
    except Exception:  # noqa: BLE001
        return False


def find_blender() -> str | None:
    now = time.monotonic()
    if _BLENDER_PROBE_CACHE["path"] and (now - _BLENDER_PROBE_CACHE["ts"]) < 60.0:
        if Path(_BLENDER_PROBE_CACHE["path"]).is_file():
            return str(_BLENDER_PROBE_CACHE["path"])
    for c in [
        get_config().blender_bin_override,
        shutil.which("blender") or "",
        "/opt/blender/blender",
        "/tmp/blender/blender",
    ]:
        if c and Path(c).is_file() and os.access(c, os.X_OK):
            if _probe_blender(c):
                _BLENDER_PROBE_CACHE["path"] = c
                _BLENDER_PROBE_CACHE["ts"] = now
                return c
    return None


def _latest_blender_release(major: str) -> tuple[str, str, str]:
    """Gibt `(tarball_url, fname, expected_sha256)` des neuesten LTS-Patch-Releases zurück."""
    base = f"https://download.blender.org/release/Blender{major}/"
    with urllib.request.urlopen(base, timeout=30) as resp:
        html = resp.read().decode("utf-8", "ignore")
    matches = re.findall(rf"blender-{re.escape(major)}\.(\d+)-linux-x64\.tar\.xz", html)
    if not matches:
        raise RuntimeError(f"Kein portables Blender {major} unter {base} gefunden.")
    patch = max(int(x) for x in matches)
    version = f"{major}.{patch}"
    fname = f"blender-{version}-linux-x64.tar.xz"
    with urllib.request.urlopen(f"{base}blender-{version}.sha256", timeout=30) as resp:
        sha_txt = resp.read().decode("utf-8", "ignore")
    sha = ""
    for line in sha_txt.splitlines():
        if fname in line:
            sha = line.split()[0].strip().lower()
            break
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise RuntimeError(f"Kein gültiger offizieller SHA256 für {fname} unter {base} gefunden – Download abgebrochen.")
    return base + fname, fname, sha


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _download_with_timeout(url: str, dest: Path, timeout: int = 45) -> None:
    part = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "agent-workstation/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp, open(part, "wb") as out:
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            out.write(chunk)
    os.replace(part, dest)


def _extract_blender_archive(archive: Path, stage: Path, trace: list[dict[str, Any]]) -> None:
    cpus = effective_cpus()
    xz_bin = shutil.which("xz")
    if xz_bin:
        # Multithread-Dekompression über alle effektiven Container-Threads
        cmd = ["tar", "-I", f"{xz_bin} -T{cpus}", "-xf", str(archive), "-C", str(stage)]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180, check=False)
        if proc.returncode == 0:
            trace.append(_trace("blender_extract_multithread", f"Entpackt via xz -T{cpus}", f"Extracted via xz -T{cpus}"))
            return
        log.debug("tar/xz CLI fehlgeschlagen (%s) -> Python Fallback", scrub(proc.stderr[-200:]))
    with tarfile.open(archive) as tf:
        try:
            tf.extractall(stage, filter="data")
        except TypeError:
            tf.extractall(stage)
    trace.append(_trace("blender_extract_python_fallback", "Fallback: Python tarfile (1 Thread)", "Fallback: Python tarfile (1 thread)"))


def ensure_portable_blender(major: str | None = None) -> str:
    """Thread-sicher: prüft `/tmp/blender`, verifiziert Archiv-SHA256, entpackt atomar nach `/tmp/blender`."""
    major = major or get_config().blender_major
    existing = find_blender()
    if existing:
        return existing
    with _BLENDER_INSTALL_LOCK:
        existing = find_blender()  # Double-check nach Lock-Erwerb
        if existing:
            return existing
        trace: list[dict[str, Any]] = []
        store = get_store()
        tools_dir = mount_root() / "tools" if store.mount_active else (local_root() / "tools_cache")
        tools_dir.mkdir(parents=True, exist_ok=True)
        marker = tools_dir / f".sha256_ok_{major}.json"
        verified_hashes: dict[str, str] = {}
        if marker.is_file():
            try:
                verified_hashes = json.loads(marker.read_text("utf-8"))
            except Exception:  # noqa: BLE001
                verified_hashes = {}

        cached = sorted(tools_dir.glob(f"blender-{major}.*-linux-x64.tar.xz"))
        if cached:
            archive = cached[-1]
            url, latest_fname, expected_sha = _latest_blender_release(major)
            if archive.name != latest_fname and not verified_hashes.get(archive.name):
                # Vorhandenen älteren Cache ebenfalls gegen dessen offizielle .sha256 prüfen
                ver = re.search(rf"blender-({re.escape(major)}\.\d+)-linux-x64", archive.name)
                if ver:
                    base = f"https://download.blender.org/release/Blender{major}/"
                    with urllib.request.urlopen(f"{base}blender-{ver.group(1)}.sha256", timeout=30) as resp:
                        for line in resp.read().decode("utf-8", "ignore").splitlines():
                            if archive.name in line:
                                expected_sha = line.split()[0].strip().lower()
                                break
            digest = _sha256_file(archive)
            if digest != expected_sha:
                log.warning("SHA256-Mismatch bei gecachtem %s -> lade neu", archive.name)
                trace.append(_trace("blender_cache_sha_mismatch", "Cache-Hash ungültig -> Neudownload", "Cached archive hash mismatch -> re-download"))
                archive = tools_dir / latest_fname
                _download_with_timeout(url, archive)
                if _sha256_file(archive) != expected_sha:
                    archive.unlink(missing_ok=True)
                    raise RuntimeError("SHA256-Prüfung des Blender-Downloads fehlgeschlagen / SHA256 mismatch after download.")
            else:
                trace.append(_trace("blender_sha256_verified", f"SHA256 von {archive.name} verifiziert", f"Verified SHA256 of {archive.name}"))
        else:
            url, fname, expected_sha = _latest_blender_release(major)
            archive = tools_dir / fname
            _download_with_timeout(url, archive)
            if _sha256_file(archive) != expected_sha:
                archive.unlink(missing_ok=True)
                raise RuntimeError("SHA256-Prüfung des Blender-Downloads fehlgeschlagen / SHA256 mismatch.")
            trace.append(_trace("blender_download_sha256_ok", f"{fname} geladen & SHA256 OK", f"Downloaded {fname} & verified SHA256"))

        verified_hashes[archive.name] = expected_sha
        try:
            marker.write_text(json.dumps(verified_hashes, indent=2), "utf-8")
        except OSError:
            pass

        target = Path("/tmp/blender")
        stage = Path(f"/tmp/blender_extract_{os.getpid()}")
        new_dir = Path(f"/tmp/blender.new.{os.getpid()}")
        shutil.rmtree(stage, ignore_errors=True)
        shutil.rmtree(new_dir, ignore_errors=True)
        stage.mkdir(parents=True, exist_ok=True)
        try:
            _extract_blender_archive(archive, stage, trace)
            subdirs = [p for p in stage.iterdir() if p.is_dir()]
            if not subdirs:
                raise RuntimeError("Blender-Archiv enthielt kein Verzeichnis / Empty archive.")
            shutil.move(str(subdirs[0]), str(new_dir))
            binary = new_dir / "blender"
            binary.chmod(0o755)
            if not _probe_blender(str(binary)):
                raise RuntimeError("Entpacktes Blender antwortet nicht auf --version.")
            old_dir = Path(f"/tmp/blender.old.{os.getpid()}")
            if target.exists():
                os.replace(target, old_dir)
            os.replace(new_dir, target)  # atomarer Swap
            shutil.rmtree(old_dir, ignore_errors=True)
        finally:
            shutil.rmtree(stage, ignore_errors=True)
            shutil.rmtree(new_dir, ignore_errors=True)

        final_bin = str(target / "blender")
        _BLENDER_PROBE_CACHE["path"] = final_bin
        _BLENDER_PROBE_CACHE["ts"] = time.monotonic()
        log.info("Blender bereit: %s", final_bin)
        return final_bin


# ============================================================================
# Blender Entry: erzwingt Settings NACH dem User-exec & sammelt User-Renders ein
# ============================================================================
BLENDER_ENTRY = r'''
import bpy, json, os, shutil, sys, time, traceback
from pathlib import Path

cfg = json.loads(os.environ.get("AGENT_BLENDER_CFG", "{}"))
job_dir = Path(cfg["job_dir"])
render_dir = Path(cfg["render_dir"])
assets_dir = Path(cfg["assets_dir"])
render_dir.mkdir(parents=True, exist_ok=True)

def enforce_settings():
    scene = bpy.context.scene
    if bpy.context.window is not None:
        scene = bpy.context.window.scene or scene
    scene.render.engine = "CYCLES"
    scene.render.threads_mode = "FIXED"
    scene.render.threads = int(cfg.get("threads", 4))
    device = cfg.get("device", "CPU").upper()
    if device != "CPU":
        try:
            prefs = bpy.context.preferences.addons["cycles"].preferences
            prefs.compute_device_type = device
            prefs.get_devices()
            found = []
            for d in prefs.devices:
                d.use = (d.type == device)
                if d.use:
                    found.append(f"{d.name} ({d.type})")
            if found:
                scene.cycles.device = "GPU"
                print("[AGENT] GPU-Devices aktiv:", ", ".join(found), flush=True)
            else:
                print("[AGENT] Kein GPU-Device gefunden -> CPU Fallback", flush=True)
                scene.cycles.device = "CPU"
        except Exception as exc:
            print("[AGENT] GPU-Setup fehlgeschlagen -> CPU:", exc, flush=True)
            scene.cycles.device = "CPU"
    else:
        scene.cycles.device = "CPU"
        print(f"[AGENT] CPU-Rendering mit {scene.render.threads} Threads", flush=True)

    scene.cycles.samples = int(cfg.get("samples", 64))
    scene.cycles.use_denoising = True
    max_px = int(cfg.get("max_pixels") or 0)
    if max_px > 0:
        rx = max(16, int(scene.render.resolution_x))
        ry = max(16, int(scene.render.resolution_y))
        scale = min(1.0, max_px / float(max(rx, ry)))
        scene.render.resolution_x = max(16, int(rx * scale))
        scene.render.resolution_y = max(16, int(ry * scale))
        scene.render.resolution_percentage = 100
        scene.frame_start = 1
        scene.frame_end = 1
        print(f"[AGENT] GUEST_PIXEL_CAP={scene.render.resolution_x}x{scene.render.resolution_y}", flush=True)
    else:
        scene.render.resolution_percentage = int(cfg.get("resolution_pct", 100))
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.filepath = cfg.get("output_prefix")
    return scene

def snapshot_images():
    found = {}
    for p in job_dir.rglob("*"):
        if p.is_file() and p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".exr"}:
            if assets_dir in p.parents:
                continue
            found[str(p)] = p.stat().st_mtime_ns
    return found

enforce_settings()
before_imgs = snapshot_images()
t_start = time.time()

def make_guest_builtins():
    """Zweite Verteidigungslinie NUR für Gast-Skripte: kein open/eval/exec/getattr, Import-Allowlist.

    Unser Entry selbst läuft außerhalb dieses Dicts mit vollen Rechten; selbst wenn ein AST-Konstrukt
    übersehen würde, fehlen im Gast-Namespace die Datei-/Import-/Reflexions-Builtins.
    """
    import builtins as _b
    names = (
        "abs", "all", "any", "bool", "dict", "enumerate", "filter", "float", "format", "frozenset",
        "hasattr", "hex", "int", "isinstance", "issubclass", "iter", "len", "list", "map", "max", "min",
        "next", "object", "oct", "ord", "pow", "print", "range", "repr", "reversed", "round", "set",
        "slice", "sorted", "str", "sum", "tuple", "zip",
        "ArithmeticError", "AttributeError", "Exception", "IndexError", "KeyError", "LookupError",
        "NotImplementedError", "OverflowError", "RuntimeError", "StopIteration", "TypeError", "ValueError", "ZeroDivisionError",
        "True", "False", "None", "NotImplemented", "Ellipsis",
    )
    safe = {n: getattr(_b, n) for n in names if hasattr(_b, n)}
    allowed_mods = {"bpy", "bmesh", "math", "mathutils", "random"}
    real_import = _b.__import__

    def safe_import(name, globals=None, locals=None, fromlist=(), level=0):
        root = str(name).split(".")[0]
        if int(level or 0) != 0 or root not in allowed_mods:
            raise ImportError(f"[GAST-SANDBOX] Import '{name}' blockiert (nur {sorted(allowed_mods)})")
        return real_import(name, globals, locals, fromlist, level)

    safe["__import__"] = safe_import
    return safe

script_path = cfg["script_path"]
with open(script_path, "r", encoding="utf-8") as fh:
    code = fh.read()
if cfg.get("guest"):
    user_globals = {"__name__": "__guest_scene__", "__builtins__": make_guest_builtins(), "bpy": bpy}
else:
    user_globals = {"__name__": "__main__", "bpy": bpy}
exec(compile(code, script_path, "exec"), user_globals)

# --- NACH dem User-Skript: aktive Szene ggf. durch open_mainfile/set scene gewechselt -> erneut erzwingen!
scene = enforce_settings()
print("[AGENT] SETTINGS_ENFORCED_AFTER_EXEC=1", flush=True)

# Hat das User-Skript bereits selbst gerendert (z. B. eigener filepath außerhalb renders/)?
after_imgs = snapshot_images()
new_user_imgs = [Path(p) for p, mt in after_imgs.items() if p not in before_imgs or mt != before_imgs[p]]
collected = 0
for p in new_user_imgs:
    if render_dir not in p.parents and p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
        dst = render_dir / f"user_{p.name}"
        try:
            shutil.copy2(p, dst)
            collected += 1
        except Exception as exc:
            print(f"[AGENT][WARN] Konnte {p} nicht einsammeln: {exc}", flush=True)
if collected:
    print(f"[AGENT] USER_FRAMES_COLLECTED={collected}", flush=True)

frame_start = int(cfg.get("frame_start", 1))
frame_end = int(cfg.get("frame_end", 1))
existing = [p for p in render_dir.iterdir() if p.suffix.lower() in {".png", ".jpg", ".jpeg"}]

if frame_end > frame_start:
    scene.frame_start = frame_start
    scene.frame_end = frame_end
    bpy.ops.render.render(animation=True)
elif not existing:
    if frame_start > 0:
        scene.frame_set(frame_start)
    scene.render.filepath = str(render_dir / "frame_")
    bpy.ops.render.render(write_still=True)
else:
    print(f"[AGENT] SKIP_DUPLICATE_RENDER=1 (bereits {len(existing)} Frame(s) vorhanden)", flush=True)

if cfg.get("save_blend"):
    try:
        bpy.ops.wm.save_as_mainfile(filepath=cfg["save_blend"])
    except Exception as exc:
        print(f"[AGENT][WARN] save_as_mainfile fehlgeschlagen: {exc}", flush=True)

final_frames = [p for p in render_dir.iterdir() if p.suffix.lower() in {".png", ".jpg", ".jpeg"}]
print(f"[AGENT] FRAMES_IN_RENDER_DIR={len(final_frames)}", flush=True)
if not final_frames:
    print("[AGENT][WARN] NO_FRAMES_PRODUCED: Kein PNG/JPG in renders/ erzeugt.", flush=True)
print("[AGENT] RENDER_DONE", flush=True)
'''


def parse_blender_progress(log_text: str, samples: int) -> dict[str, Any]:
    """Parst Cycles-Fortschritt (`Fra:`, `Sample X/Y`, `Rendered n/tiles`, `Remaining:`)."""
    pct: float | None = None
    detail = ""
    matches = re.findall(r"Sample\s+(\d+)\s*/\s*(\d+)", log_text)
    if matches:
        cur, tot = int(matches[-1][0]), max(1, int(matches[-1][1]))
        pct = round(min(100.0, cur / tot * 100.0), 1)
        detail = f"Sample {cur}/{tot}"
    else:
        tiles = re.findall(r"Rendered\s+(\d+)/(\d+)\s+Tiles", log_text)
        if tiles:
            cur, tot = int(tiles[-1][0]), max(1, int(tiles[-1][1]))
            pct = round(min(99.0, cur / tot * 100.0), 1)
            detail = f"Tiles {cur}/{tot}"
    rem = re.findall(r"Remaining:([0-9:.]+)", log_text)
    fra = re.findall(r"Fra:(\d+)", log_text)
    if fra:
        detail = f"Fra:{fra[-1]} · {detail}".strip(" ·")
    if rem:
        detail += f" · ETA {rem[-1]}"
    return {"pct": pct, "detail": detail}


def estimate_command_duration(cmd: list[str], cwd: str, env: dict[str, str], timeout: int, *_: Any) -> int:
    return int(min(max(15, int(timeout)), get_config().max_gpu_duration))


def sync_pgid_from_disk(job_dir: Path, job_id: str) -> None:
    """Übernimmt die PGID aus dem ZeroGPU-Fork-Worker in die Registry des Hauptprozesses (für Attach/Kill)."""
    pgid_file = job_dir / ".pgid"
    try:
        if pgid_file.is_file():
            pgid_val = int(pgid_file.read_text("ascii").strip())
            if pgid_val > 1:
                update_job(job_id, pgid=pgid_val)
    except (OSError, ValueError):
        pass


@spaces.GPU(duration=estimate_command_duration, size=gpu_size())
def _gpu_run_command(cmd: list[str], cwd: str, env: dict[str, str], timeout: int) -> dict[str, Any]:
    t0 = time.perf_counter()
    req_s = estimate_command_duration(cmd, cwd, env, timeout)
    mp = ManagedProcess(cmd, cwd, env, timeout, Path(cwd).parent / "gpu_logs", collect_metrics=False)
    mp.wait()
    res = mp.finish(requested_gpu_duration_s=req_s)
    res["gpu_call_wall_s"] = round(time.perf_counter() - t0, 2)
    return res


def _run_cpu_command(cmd: list[str], cwd: str, env: dict[str, str], timeout: int) -> dict[str, Any]:
    mp = ManagedProcess(cmd, cwd, env, timeout, Path(cwd).parent / "cpu_logs", collect_metrics=False)
    mp.wait()
    return mp.finish(requested_gpu_duration_s=0)


# ============================================================================
# Gast-Blender-Sandbox (Showcase): AST-Allowlist + harte Ressourcen-Caps
# ============================================================================
GUEST_ALLOWED_IMPORTS = {"bpy", "bmesh", "math", "mathutils", "random"}
GUEST_BLOCKED_CALLS = {
    "open", "eval", "exec", "compile", "__import__", "input", "breakpoint", "exit", "quit",
    "globals", "locals", "vars", "dir", "getattr", "setattr", "delattr", "memoryview",
}
# `bpy.ops.*` als ALLOWLIST statt Sperrliste:
# Warum: Unser Entry erzwingt Auflösungs-/Sample-/Pfad-Caps NACH dem User-Skript. Operatoren wie
# `wm.save_as_mainfile`, `wm.obj_export`, `render.render` (8000x8000 vor den Caps!), `script.*`,
# `preferences.addon_install` oder `image.save*` gehören NICHT in fremde Showcase-Skripte.
GUEST_ALLOWED_OPS_PREFIXES = (
    "mesh.", "object.", "curve.", "surface.", "metaball.", "armature.", "lattice.",
    "material.", "world.", "node.", "transform.", "scene.", "uv.", "pose.", "anim.",
    "grease_pencil.", "gpencil.", "font.",
)
GUEST_BLOCKED_OPS_EXACT = {"font.open", "object.make_links_data", "scene.render_view_add"}
GUEST_BLOCKED_ATTRS = {
    "subprocess", "system", "popen", "load_library", "as_pointer", "from_pydata_external",
    "save", "save_render", "save_as", "save_as_mainfile", "save_mainfile", "save_as_copy",
    "write", "libraries", "load", "open", "open_mainfile", "read_factory_settings", "read_homefile",
    "unpack_all", "pack_all", "timers", "driver_namespace", "handlers", "execfile", "mro",
}
# Interne bpy-Namespaces & dateiladende Collections (Schutz vor Lesen aus /data oder /proc sowie Disk-Writes).
GUEST_BLOCKED_BPY_PREFIXES = (
    "bpy.app", "bpy.types", "bpy.utils", "bpy.path",
    "bpy.data.libraries", "bpy.data.texts", "bpy.data.movieclips", "bpy.data.sounds",
    "bpy.data.cache_files", "bpy.data.volumes", "bpy.data.fonts",
)
_ANON_LAST_RUN: dict[str, float] = {}
_ANON_ACTIVE_LOCK = threading.Lock()


def _attr_dotted(node: ast.AST) -> str:
    parts: list[str] = []
    cur = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
    return ".".join(reversed(parts))


def _collect_bpy_aliases(tree: ast.AST) -> dict[str, str]:
    """Löst einfache Aliase auf (`import bpy as b`, `from bpy import ops`, `r = b.ops.render`).

    Warum: Eine reine Prüfung auf Literal `bpy.ops.render.render` ließe sich sonst über einen Alias umgehen.
    """
    aliases: dict[str, str] = {"bpy": "bpy"}

    def _resolve(n: ast.AST) -> str:
        d = _attr_dotted(n)
        if not d:
            return ""
        head, *rest = d.split(".")
        base = aliases.get(head)
        return ".".join([base, *rest]) if base else ""

    for _ in range(8):
        changed = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    root = a.name.split(".")[0]
                    if root in GUEST_ALLOWED_IMPORTS:
                        # Ohne `as` bindet `import bpy.ops` den Namen `bpy`; mit `as` den Alias auf den vollen Pfad.
                        bound = a.asname or root
                        full = a.name if a.asname else root
                        if aliases.get(bound) != full:
                            aliases[bound] = full
                            changed = True
            elif isinstance(node, ast.ImportFrom) and node.module:
                mod_root = node.module.split(".")[0]
                if mod_root in GUEST_ALLOWED_IMPORTS:
                    for a in node.names:
                        if a.name == "*":
                            continue
                        bound = a.asname or a.name
                        full = f"{node.module}.{a.name}"
                        if aliases.get(bound) != full:
                            aliases[bound] = full
                            changed = True
            elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                res = _resolve(node.value)
                if res.startswith("bpy"):
                    tgt = node.targets[0].id
                    if aliases.get(tgt) != res:
                        aliases[tgt] = res
                        changed = True
        if not changed:
            break
    return aliases


def validate_guest_blender_script(code: str) -> None:
    """Statische AST-Allowlist für fremde Showcase-Skripte (plus Restricted-Builtins zur Laufzeit)."""
    raw = (code or "").encode("utf-8")
    if len(raw) > get_config().guest_max_script_bytes:
        raise PermissionError(f"Gast-Skript zu groß (>{get_config().guest_max_script_bytes} Bytes).")
    try:
        tree = ast.parse(code or "", mode="exec")
    except SyntaxError as exc:
        raise ValueError(f"SyntaxError im Blender-Skript: Zeile {exc.lineno}") from exc

    aliases = _collect_bpy_aliases(tree)

    def _resolved(node: ast.AST) -> str:
        d = _attr_dotted(node)
        if not d:
            return ""
        head, *rest = d.split(".")
        base = aliases.get(head)
        return ".".join([base, *rest]) if base else d

    def _check_op_path(dotted: str) -> None:
        if not dotted.startswith("bpy.ops."):
            return
        op_rel = dotted[len("bpy.ops.") :]
        # Zwischenknoten wie `bpy.ops.object` in `bpy.ops.object.select_all(...)`:
        # erlaubte Gruppen ok; gesperrte Gruppen (`wm`, `render`, `script`, ...) schon beim Referenzieren dicht.
        if "." not in op_rel:
            allowed = f"{op_rel}." in GUEST_ALLOWED_OPS_PREFIXES
        else:
            allowed = op_rel not in GUEST_BLOCKED_OPS_EXACT and op_rel.startswith(GUEST_ALLOWED_OPS_PREFIXES)
        if not allowed:
            raise PermissionError(
                f"[GAST-SANDBOX] Operator '{dotted}' ist nicht in der Szenebau-Allowlist – "
                "der Job rendert & speichert selbst mit sicheren Limits."
            )

    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names):
                raise PermissionError("[GAST-SANDBOX] Wildcard-Imports sind deaktiviert.")
            mods = (
                [a.name.split(".")[0] for a in node.names]
                if isinstance(node, ast.Import)
                else [str(node.module or "").split(".")[0]]
            )
            for m in mods:
                if m not in GUEST_ALLOWED_IMPORTS:
                    raise PermissionError(f"[GAST-SANDBOX] Import '{m}' nicht erlaubt (nur {sorted(GUEST_ALLOWED_IMPORTS)}).")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__") or node.attr in GUEST_BLOCKED_ATTRS:
                raise PermissionError(f"[GAST-SANDBOX] Attribut '.{node.attr}' ist für Gäste gesperrt.")
            dotted = _resolved(node)
            if any(dotted == p or dotted.startswith(p + ".") for p in GUEST_BLOCKED_BPY_PREFIXES):
                raise PermissionError(f"[GAST-SANDBOX] Namespace '{dotted}' ist für Gäste gesperrt.")
            _check_op_path(dotted)
        elif isinstance(node, ast.Name):
            if node.id.startswith("__") or (isinstance(node.ctx, ast.Load) and node.id in GUEST_BLOCKED_CALLS):
                raise PermissionError(f"[GAST-SANDBOX] Name '{node.id}' ist für Gäste gesperrt.")
            # Direkter Zugriff auf Operator-Funktion (`from bpy.ops.render import render`) ohne ast.Attribute:
            resolved_name = aliases.get(node.id, "")
            if isinstance(node.ctx, ast.Load) and resolved_name.startswith("bpy.ops.") and "." in resolved_name[len("bpy.ops.") :]:
                _check_op_path(resolved_name)
        elif isinstance(node, (ast.ClassDef, ast.Lambda, ast.With, ast.AsyncWith, ast.AsyncFunctionDef, ast.Await, ast.Global, ast.Nonlocal)):
            raise PermissionError(
                f"[GAST-SANDBOX] {type(node).__name__} ist im Gast-Modus deaktiviert (nur synchroner Szenebau)."
            )


def apply_guest_blender_caps(
    actor: Actor,
    *,
    samples: int,
    device: str,
    resolution_pct: int,
    frame_start: int,
    frame_end: int,
    timeout: int,
    script_code: str,
    assets_zip: str | None,
    trace: list[dict[str, Any]],
) -> dict[str, Any]:
    """Gibt gedeckelte Render-Parameter für Nicht-Owner zurück. Owner läuft unbegrenzt (nur Server-Guards)."""
    if actor.is_owner:
        return {
            "samples": int(samples), "device": str(device).upper(), "resolution_pct": int(resolution_pct),
            "frame_start": int(frame_start), "frame_end": int(frame_end), "timeout": int(timeout),
            "max_pixels": 0, "save_blend": True,
        }
    if not actor.can_demo_blender:
        raise PermissionError("[LOCKED] Gast-Blender-Demo ist deaktiviert / guest blender demo disabled.")
    cfg = get_config()
    validate_guest_blender_script(script_code)
    if assets_zip:
        raise PermissionError("[GAST-SANDBOX] Asset-ZIP-Uploads sind im Gast-Modus deaktiviert.")
    dev = str(device).upper()
    if dev != "CPU":
        # Gast-GPU NUR mit HF-OAuth-Login: spaces.zero liest den User-Token aus den Request-Headern
        # -> verbraucht die ZeroGPU-Quota DES GASTS, niemals die des Space-Owners!
        if not actor.is_hf_logged_in:
            raise PermissionError("[GAST-SANDBOX] GPU im Showcase nur mit HF-Login (eigene ZeroGPU-Quota) – sonst bitte CPU.")
        timeout_cap = cfg.guest_auth_gpu_s
    else:
        timeout_cap = cfg.guest_auth_cpu_s if actor.is_hf_logged_in else cfg.guest_anon_cpu_s

    sample_cap = cfg.guest_auth_max_samples if actor.is_hf_logged_in else cfg.guest_anon_max_samples
    max_px = cfg.guest_auth_max_px if actor.is_hf_logged_in else cfg.guest_anon_max_px

    if not actor.is_hf_logged_in:
        now = time.monotonic()
        if not _ANON_ACTIVE_LOCK.acquire(blocking=False):
            raise RuntimeError("[GAST-SANDBOX] Gerade läuft bereits eine anonyme Mini-Demo – bitte kurz warten oder einloggen.")
        last = _ANON_LAST_RUN.get(actor.session_id, 0.0)
        if now - last < 10.0:
            _ANON_ACTIVE_LOCK.release()
            raise RuntimeError("[GAST-SANDBOX] Bitte 10s zwischen anonymen Demo-Renders warten (oder per HF-Login ohne Wartezeit).")
        _ANON_LAST_RUN[actor.session_id] = now

    capped = {
        "samples": max(1, min(int(samples), sample_cap)),
        "device": dev if (dev in {"OPTIX", "CUDA"} and actor.is_hf_logged_in) else "CPU",
        "resolution_pct": 100,
        "frame_start": 1,
        "frame_end": 1,
        "timeout": max(10, min(int(timeout), timeout_cap)),
        "max_pixels": max_px,
        "save_blend": False,
    }
    trace.append(
        _trace(
            "guest_caps_enforced",
            f"Gast-Limits: ≤{capped['samples']} Samples, ≤{max_px}px, 1 Frame, ≤{capped['timeout']}s, AST-Allowlist",
            f"Guest caps: ≤{capped['samples']} samples, ≤{max_px}px, 1 frame, ≤{capped['timeout']}s, AST allowlist",
        )
    )
    return capped


def release_anon_slot(actor: Actor) -> None:
    if not actor.is_owner and not actor.is_hf_logged_in:
        try:
            _ANON_ACTIVE_LOCK.release()
        except RuntimeError:
            pass


# ============================================================================
# Zip-Slip-sicheres Entpacken (Punkt 2)
# ============================================================================
def _safe_extract_zip(zip_path: str, dest_dir: Path) -> None:
    dest_root = dest_dir.resolve()
    dest_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        for member in zf.infolist():
            name = member.filename.replace("\\", "/")
            if "\x00" in name or name.startswith("/") or re.match(r"^[A-Za-z]:", name):
                raise ValueError(f"Ungültiger Pfad im ZIP / Invalid ZIP path: {member.filename}")
            # Symlinks in ZIPs ablehnen (Unix-Mode S_IFLNK = 0o120000)
            mode = (member.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise ValueError(f"Symlinks im ZIP nicht erlaubt / ZIP symlinks rejected: {member.filename}")
            target = (dest_root / safe_relpath(name, allow_empty=True)).resolve()
            if target != dest_root and not target.is_relative_to(dest_root):
                raise ValueError(f"ZIP-Pfad verlässt Zielordner / Zip-Slip blocked: {member.filename}")
        zf.extractall(dest_root)


# ============================================================================
# Blender Render Job (Generator mit Live-Log + synchroner Wrapper)
# ============================================================================
def blender_render_job_stream(
    job_dir: Path,
    script_code: str,
    assets_zip: str | None,
    samples: int,
    device: str,
    resolution_pct: int,
    frame_start: int,
    frame_end: int,
    timeout: int,
    actor: Actor | None = None,
    auto_install: bool = True,
    collect_metrics: bool = False,
) -> Iterator[dict[str, Any]]:
    act = actor or OWNER_ACTOR
    store = get_store()
    ensure_free_space()
    durable_base = f"{act.home_prefix}/blender/{job_dir.name}"
    persist_private = can_persist_private(act)
    trace: list[dict[str, Any]] = []
    if not persist_private:
        trace.append(
            _trace(
                "guest_ephemeral_only",
                "Showcase-Demo: Ergebnis nur flüchtig im Browser/Download, kein Bucket-Schreibzugriff",
                "Showcase demo: ephemeral browser/download result only, zero bucket writes",
            )
        )
    anon_slot_held = False
    register_job(
        job_dir.name, act, "blender_render", title=f"Blender {str(device).upper()} · {int(samples)} spp",
        log_paths=[str(job_dir / "stdout.log"), str(job_dir / "gpu_logs" / "stdout.log")],
        run_mode="warm" if find_blender() else "cold",
    )
    try:
        capped = apply_guest_blender_caps(
            act, samples=samples, device=device, resolution_pct=resolution_pct,
            frame_start=frame_start, frame_end=frame_end, timeout=timeout,
            script_code=script_code, assets_zip=assets_zip, trace=trace,
        )
        anon_slot_held = not act.is_owner and not act.is_hf_logged_in
        samples = capped["samples"]
        device = capped["device"]
        resolution_pct = capped["resolution_pct"]
        frame_start = capped["frame_start"]
        frame_end = capped["frame_end"]
        timeout = capped["timeout"]

        update_job(job_dir.name, phase="setup", detail="Blender prüfen / checking Blender")
        yield {"done": False, "phase": "setup", "pct": 0.0, "detail": "Blender prüfen / checking Blender", "log": "", "workarounds": trace}
        blender = find_blender()
        if not blender and auto_install:
            if not act.is_owner:
                raise RuntimeError("[GAST-SANDBOX] Blender wird gerade vom Owner bereitgestellt – bitte gleich nochmal versuchen.")
            blender = ensure_portable_blender()
            trace.append(_trace("blender_ready", f"Blender bereit: {blender}", f"Blender ready: {blender}"))
        if not blender:
            raise RuntimeError("Blender nicht gefunden / Blender not found (use /install_blender).")
        update_job(job_dir.name, run_mode="warm", phase="running")

        assets_dir = job_dir / "assets"
        assets_dir.mkdir(parents=True, exist_ok=True)
        if assets_zip and Path(assets_zip).is_file():
            _safe_extract_zip(assets_zip, assets_dir)
            trace.append(_trace("assets_zip_verified", "Assets-ZIP ohne Symlinks/Traversal entpackt", "Extracted assets ZIP (no symlinks/traversal)"))

        render_dir = job_dir / "renders"
        render_dir.mkdir(parents=True, exist_ok=True)
        script_path = job_dir / "user_scene.py"
        script_path.write_text(script_code, "utf-8")
        entry_path = job_dir / "_entry.py"
        entry_path.write_text(BLENDER_ENTRY, "utf-8")
        if persist_private:
            store.upload_file(script_path, f"{durable_base}/user_scene.py", actor=act)

        threads = effective_cpus()
        use_gpu = str(device).upper() in {"OPTIX", "CUDA", "HIP", "METAL", "ONEAPI"}
        eff_timeout = min(int(timeout), get_config().max_gpu_duration) if use_gpu else int(timeout)
        if use_gpu and int(timeout) > eff_timeout:
            trace.append(
                _trace(
                    "gpu_timeout_capped",
                    f"GPU-Timeout {timeout}s auf MAX_GPU_DURATION={eff_timeout}s gedeckelt",
                    f"Capped GPU timeout {timeout}s to MAX_GPU_DURATION={eff_timeout}s",
                )
            )

        cfg = {
            "job_dir": str(job_dir),
            "render_dir": str(render_dir),
            "assets_dir": str(assets_dir),
            "script_path": str(script_path),
            "samples": int(samples),
            "device": str(device).upper(),
            "threads": threads,
            "resolution_pct": int(resolution_pct),
            "max_pixels": capped["max_pixels"],
            "output_prefix": str(render_dir / "frame_"),
            "frame_start": int(frame_start),
            "frame_end": int(frame_end),
            "save_blend": str(job_dir / "scene.blend") if capped["save_blend"] else "",
            "guest": not act.is_owner,
        }
    except Exception:
        if anon_slot_held:
            release_anon_slot(act)
        update_job(job_dir.name, status="error", phase="rejected")
        raise
    env = build_child_env(
        actor_id=act.actor_id,
        job_dir=job_dir,
        task_kind="blender_gpu" if use_gpu else "blender_cpu",
        home_dir=job_dir / "home",
        tmp_dir=job_dir / "tmp",
        extra={
            "AGENT_BLENDER_CFG": json.dumps(cfg),
            "AGENT_ASSETS_DIR": str(assets_dir),
        },
    )
    cmd = [blender, "-b", "--factory-startup", "--python-exit-code", "1", "-t", str(threads), "-P", str(entry_path)]

    if use_gpu:
        # ZeroGPU: Fork-Worker führt ManagedProcess aus; wir pollen Logdateien aus dem Hauptprozess
        log_dir = job_dir / "gpu_logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        t0 = time.perf_counter()
        req_s = estimate_command_duration(cmd, str(job_dir), env, eff_timeout)

        def _bg() -> list[Any]:
            holder: list[Any] = []
            holder.append(_gpu_run_command(cmd, str(job_dir), env, eff_timeout))
            return holder

        # Hinweis: _gpu_run_command blockiert bis Worker fertig -> in eigenem Thread starten, damit UI streamt
        holder: list[Any] = []
        err_box: list[BaseException] = []

        def _call() -> None:
            try:
                holder.append(_gpu_run_command(cmd, str(job_dir), env, eff_timeout))
            except BaseException as exc:  # noqa: BLE001
                err_box.append(exc)

        th = threading.Thread(target=_call, daemon=True)
        th.start()
        last_log = ""
        try:
            while th.is_alive():
                time.sleep(0.8)
                sync_pgid_from_disk(job_dir, job_dir.name)
                live = tail_file(log_dir / "stdout.log") + ("\n" + tail_file(log_dir / "stderr.log") if (log_dir / "stderr.log").exists() else "")
                prog = parse_blender_progress(live, int(samples))
                update_job(job_dir.name, phase="render_gpu", pct=prog["pct"], detail=prog["detail"] or "ZeroGPU aktiv")
                if live != last_log:
                    last_log = live
                    yield {"done": False, "phase": "render_gpu", "pct": prog["pct"], "detail": prog["detail"] or "ZeroGPU aktiv", "log": live, "workarounds": trace}
            th.join()
            if err_box:
                raise err_box[0]
            result = dict(holder[0])
            result["gpu_call_wall_s"] = round(time.perf_counter() - t0, 2)
            result["requested_gpu_duration_s"] = req_s
        finally:
            release_anon_slot(act)
    else:
        try:
            mp = ManagedProcess(cmd, str(job_dir), env, eff_timeout, job_dir, collect_metrics=collect_metrics, trace=trace, job_id=job_dir.name)
            last_log = ""
            while mp.poll_sample():
                live = tail_file(mp.stdout_path)
                err_live = tail_file(mp.stderr_path, 3000)
                combined = live + (f"\n--- STDERR (live) ---\n{err_live}" if err_live else "")
                prog = parse_blender_progress(combined, int(samples))
                update_job(job_dir.name, phase="render_cpu", pct=prog["pct"], detail=prog["detail"] or f"{threads} Threads aktiv")
                if combined != last_log:
                    last_log = combined
                    yield {
                        "done": False,
                        "phase": "render_cpu",
                        "pct": prog["pct"],
                        "detail": prog["detail"] or f"{threads} Threads aktiv",
                        "log": combined,
                        "workarounds": trace,
                    }
                time.sleep(0.8)
            result = mp.finish(requested_gpu_duration_s=0)
            result["stdout"] = tail_file(mp.stdout_path)
            result["stderr"] = tail_file(mp.stderr_path)
        finally:
            release_anon_slot(act)

    full_out = result.get("stdout", "")
    if "USER_FRAMES_COLLECTED=" in full_out:
        n_col = re.search(r"USER_FRAMES_COLLECTED=(\d+)", full_out)
        trace.append(
            _trace(
                "user_frames_collected",
                f"{n_col.group(1) if n_col else '?'} selbst gerenderte(s) Bild(er) eingesammelt",
                f"Collected {n_col.group(1) if n_col else '?'} user-rendered image(s)",
            )
        )
    if "SETTINGS_ENFORCED_AFTER_EXEC=1" in full_out:
        trace.append(
            _trace(
                "blender_settings_reapplied",
                "Cycles/Device/Samples/Output-Pfad nach User-exec erneut erzwungen",
                "Re-enforced Cycles/device/samples/output path after user exec",
            )
        )
    if "SKIP_DUPLICATE_RENDER=1" in full_out:
        trace.append(_trace("skip_duplicate_render", "Doppel-Render übersprungen (User-Skript hatte bereits gerendert)", "Skipped duplicate render (user script already rendered)"))

    renders = sorted(
        [p for p in render_dir.iterdir() if p.is_file() and p.suffix.lower() in {".png", ".jpg", ".jpeg"}],
        key=lambda p: p.name,
    )
    if not renders:
        trace.append(_trace("no_frames_produced", "Keine Frames in renders/ erzeugt – ZIP enthält nur Skript/Teildaten", "No frames produced – ZIP contains only script/partial data"))

    zip_path = job_dir / "blender_output.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in renders[:OUTPUT_LIMIT] + [job_dir / "scene.blend", job_dir / "user_scene.py"]:
            if p.exists():
                zf.write(p, p.relative_to(job_dir))

    render_log = job_dir / "render.log"
    render_log.write_text(result["stdout"] + "\n--- STDERR ---\n" + result["stderr"], "utf-8")
    result["threads"] = threads
    result["frames_count"] = len(renders)
    result["workarounds"] = trace

    # 3D-Modelle lokal einsammeln (für Inline-Model3D-Preview); Bucket-Upload nur mit Persistenzrecht.
    models_3d = [
        str(p) for p in sorted(job_dir.rglob("*"))
        if p.is_file() and p.suffix.lower() in {".glb", ".gltf", ".obj"} and assets_dir not in p.parents
    ]
    blend_file = job_dir / "scene.blend"
    uri = ""
    thumb_rel = ""
    if persist_private:
        # Dauerhaft sichern (Log + Meta + Frames + Thumbnails + ZIP + .blend + GLB) – Owner bzw. freigeschalteter Actor.
        uri = store.upload_file(zip_path, f"{durable_base}/{zip_path.name}", actor=act)
        store.upload_file(render_log, f"{durable_base}/render.log", actor=act)
        for idx, r in enumerate(renders[:OUTPUT_LIMIT]):
            store.upload_file(r, f"{durable_base}/{r.name}", actor=act)
            if idx == 0:
                th = make_thumbnail(r, max_px=384)
                if th:
                    store.upload_file(th, f"{durable_base}/{th.name}", actor=act)
                    store.upload_file(th, f"{act.home_prefix}/latest_blender_thumb.jpg", actor=act)
                    thumb_rel = f"{durable_base}/{th.name}"
        if renders:
            store.upload_file(renders[0], f"{act.home_prefix}/latest_blender.png", actor=act)
        if blend_file.is_file() and blend_file.stat().st_size < 150 * 1024 * 1024:
            store.upload_file(blend_file, f"{durable_base}/scene.blend", actor=act)
        for m in models_3d:
            store.upload_file(Path(m), f"{durable_base}/{Path(m).name}", actor=act)

    # Exit 0 ohne Frame ist kein erfolgreiches Blender-Ergebnis.
    final_status = "timeout" if result["timed_out"] else ("finished" if result["returncode"] == 0 and renders else "error")
    meta = {
        "job_id": job_dir.name,
        "status": final_status,
        "returncode": result["returncode"],
        "timed_out": result["timed_out"],
        "renders": len(renders),
        "uri": uri,
        "durable_prefix": durable_base if persist_private else "",
        "ephemeral": not persist_private,
        "thumb_path": thumb_rel,
        "latest_alias": f"{act.home_prefix}/latest_blender.png" if (renders and persist_private) else "",
        "duration_s": result.get("gpu_call_wall_s", result.get("elapsed_seconds")),
        "requested_gpu_duration_s": result.get("requested_gpu_duration_s", 0),
        "workarounds": trace,
        "metrics": result.get("metrics"),
    }
    (job_dir / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), "utf-8")
    if persist_private:
        store.upload_file(job_dir / "meta.json", f"{durable_base}/meta.json", actor=act)
    update_job(
        job_dir.name, status=final_status, pct=100.0 if renders else 0.0, phase="finished" if renders else "no_frames",
        meta={"frames": len(renders), "durable_prefix": durable_base if persist_private else "", "ephemeral": not persist_private},
    )

    yield {
        "done": True,
        "phase": "finished",
        "pct": 100.0 if renders else 0.0,
        "zip_path": zip_path,
        "renders": renders,
        "models_3d": models_3d,
        "result": result,
        "meta": meta,
        "log": render_log.read_text("utf-8", errors="replace")[-TAIL_CHARS:],
        "workarounds": trace,
    }


def blender_render_job(
    job_dir: Path,
    script_code: str,
    assets_zip: str | None,
    samples: int,
    device: str,
    resolution_pct: int,
    frame_start: int,
    frame_end: int,
    timeout: int,
    auto_install: bool = True,
    actor: Actor | None = None,
) -> tuple[Path, list[Path], dict[str, Any]]:
    final: dict[str, Any] = {}
    for evt in blender_render_job_stream(
        job_dir, script_code, assets_zip, samples, device, resolution_pct, frame_start, frame_end, timeout, actor=actor, auto_install=auto_install
    ):
        if evt.get("done"):
            final = evt
    if not final:
        raise RuntimeError("Blender-Stream endete ohne Ergebnis / Blender stream ended without result.")
    return final["zip_path"], final["renders"], final["result"]


# ============================================================================
# Generischer Task-Runner (CPU / GPU) mit Live-Log & Delta-Sync
# ============================================================================
def run_command_job_stream(
    job_dir: Path,
    command: str,
    files_zip: str | None,
    use_gpu: bool,
    timeout: int,
    sync_prefix: str = "",
    actor: Actor | None = None,
    collect_metrics: bool = False,
) -> Iterator[dict[str, Any]]:
    act = actor or OWNER_ACTOR
    store = get_store()
    ensure_free_space()
    trace: list[dict[str, Any]] = []
    durable_base = f"{act.home_prefix}/tasks/{job_dir.name}"

    work = job_dir / "workspace"
    work.mkdir(parents=True, exist_ok=True)
    if files_zip and Path(files_zip).is_file():
        _safe_extract_zip(files_zip, work)
        trace.append(_trace("input_zip_verified", "Input-ZIP sicher entpackt", "Safely extracted input ZIP"))

    if sync_prefix:
        clean_sync = safe_relpath(sync_prefix)
        store.pull_dir(clean_sync, work, actor=act)
        trace.append(_trace("workspace_pulled", f"Workspace geladen: {clean_sync}", f"Pulled workspace: {clean_sync}"))
    before = store.snapshot_manifest(work)

    eff_timeout = min(int(timeout), get_config().max_gpu_duration) if use_gpu else int(timeout)
    if use_gpu and int(timeout) > eff_timeout:
        trace.append(_trace("gpu_timeout_capped", f"GPU-Timeout auf {eff_timeout}s gedeckelt", f"Capped GPU timeout to {eff_timeout}s"))

    env = build_child_env(
        actor_id=act.actor_id,
        job_dir=job_dir,
        task_kind="run_gpu" if use_gpu else "run_cpu",
        home_dir=job_dir / "home",
        tmp_dir=job_dir / "tmp",
        extra={"AGENT_WORKSPACE": str(work)},
    )
    cmd = ["bash", "-lc", command]
    register_job(
        job_dir.name, act, "run_gpu" if use_gpu else "run_cpu", title=scrub(command)[:100],
        log_paths=[str(job_dir / "stdout.log"), str(job_dir / "gpu_logs" / "stdout.log")],
    )
    update_job(job_dir.name, phase="starting")
    yield {"done": False, "phase": "starting", "log": f"$ {scrub(command)}\n", "workarounds": trace}

    try:
        if use_gpu:
            holder: list[Any] = []
            err_box: list[BaseException] = []

            def _call() -> None:
                try:
                    holder.append(_gpu_run_command(cmd, str(work), env, eff_timeout))
                except BaseException as exc:  # noqa: BLE001
                    err_box.append(exc)

            th = threading.Thread(target=_call, daemon=True)
            th.start()
            log_dir = job_dir / "gpu_logs"
            while th.is_alive():
                time.sleep(0.8)
                sync_pgid_from_disk(job_dir, job_dir.name)
                live = tail_file(log_dir / "stdout.log") + "\n" + tail_file(log_dir / "stderr.log", 3000)
                update_job(job_dir.name, phase="run_gpu", detail="ZeroGPU Worker aktiv")
                yield {"done": False, "phase": "run_gpu", "log": live, "workarounds": trace}
            th.join()
            if err_box:
                raise err_box[0]
            result = dict(holder[0])
        else:
            mp = ManagedProcess(cmd, str(work), env, eff_timeout, job_dir, collect_metrics=collect_metrics, trace=trace, job_id=job_dir.name)
            while mp.poll_sample():
                live = tail_file(mp.stdout_path) + ("\n" + tail_file(mp.stderr_path, 3000) if mp.stderr_path.exists() else "")
                update_job(job_dir.name, phase="run_cpu", detail=f"läuft ({time.perf_counter() - mp.t0:.0f}s)")
                yield {"done": False, "phase": "run_cpu", "log": live, "workarounds": trace}
                time.sleep(0.8)
            result = mp.finish(requested_gpu_duration_s=0)
    except Exception:
        update_job(job_dir.name, status="error", phase="error")
        raise

    after = store.snapshot_manifest(work)
    changed = store.changed_files(before, after)
    deleted = sorted(set(before) - set(after))

    cmd_log = job_dir / "command.log"
    cmd_log.write_text(
        f"$ {scrub(command)}\n\nEXIT: {result['returncode']} (timed_out={result['timed_out']})\n\n"
        f"{result['stdout']}\n--- STDERR ---\n{result['stderr']}",
        "utf-8",
    )
    # Arbeitskopie/Log sofort im Bucket ablegen
    store.upload_file(cmd_log, f"{durable_base}/command.log", actor=act)

    synced_to = ""
    sync_bytes = 0
    if sync_prefix:
        synced_to, sync_bytes = store.sync_files(work, changed, safe_relpath(sync_prefix), actor=act)
        trace.append(
            _trace(
                "delta_synced",
                f"Delta-Sync: {len(changed)} geänderte Dateien ({sync_bytes / 1e6:.2f} MB) statt Voll-Copy",
                f"Delta sync: {len(changed)} changed files ({sync_bytes / 1e6:.2f} MB) instead of full copy",
            )
        )

    # Nur Delta + outputs/ zippen (Punkt 12); bei aktivem Sync kein doppelter Voll-Upload
    zip_candidates = [rel for rel in changed if rel.startswith("outputs/")]
    if not sync_prefix:
        zip_candidates = changed
    delta_bytes = sum((work / rel).stat().st_size for rel in zip_candidates if (work / rel).is_file())
    out_zip: Path | None = None
    zip_uri = ""
    if len(zip_candidates) <= 500 and delta_bytes <= 512 * 1024 * 1024 and (zip_candidates or not sync_prefix):
        out_zip = job_dir / ("outputs_delta.zip" if sync_prefix else "workspace_output.zip")
        with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zf:
            for rel in zip_candidates:
                zf.write(work / rel, rel)
            zf.write(cmd_log, "command.log")
            if deleted:
                zf.writestr(".deleted.json", json.dumps(deleted, indent=2))
        if not sync_prefix:
            zip_uri = store.upload_file(out_zip, f"{durable_base}/{out_zip.name}", actor=act)
        else:
            store.upload_file(out_zip, f"{durable_base}/{out_zip.name}", actor=act)
            zip_uri = store.uri_for(f"{durable_base}/{out_zip.name}")
            trace.append(_trace("no_duplicate_full_zip", "Nur Delta/outputs gezippt (kein Voll-Workspace-Doppelupload)", "Zipped delta/outputs only (no duplicate full workspace upload)"))
    else:
        trace.append(
            _trace(
                "zip_skipped_large_delta",
                f"ZIP übersprungen ({len(zip_candidates)} Dateien / {delta_bytes / 1e6:.1f} MB) – Delta liegt direkt im Sync-Prefix",
                f"Skipped ZIP ({len(zip_candidates)} files / {delta_bytes / 1e6:.1f} MB) – delta synced directly",
            )
        )

    result["workarounds"] = trace
    result["changed_files"] = len(changed)
    result["synced_bytes"] = sync_bytes
    meta = {
        "job_id": job_dir.name,
        "returncode": result["returncode"],
        "timed_out": result["timed_out"],
        "duration_s": result.get("gpu_call_wall_s", result.get("elapsed_seconds")),
        "requested_gpu_duration_s": result.get("requested_gpu_duration_s", 0),
        "uri": zip_uri or synced_to,
        "synced_to": synced_to,
        "changed_files": len(changed),
        "workarounds": trace,
        "metrics": result.get("metrics"),
    }
    (job_dir / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), "utf-8")
    store.upload_file(job_dir / "meta.json", f"{durable_base}/meta.json", actor=act)
    update_job(
        job_dir.name,
        status="timeout" if result["timed_out"] else ("finished" if result["returncode"] == 0 else "error"),
        phase="finished", pct=100.0, meta={"exit_code": result["returncode"]},
    )

    yield {
        "done": True,
        "phase": "finished",
        "out_zip": out_zip,
        "result": result,
        "meta": meta,
        "synced_to": synced_to,
        "zip_uri": zip_uri,
        "log": (
            f"Exit: {result['returncode']} · Duration: {meta['duration_s']}s · Requested GPU: {meta['requested_gpu_duration_s']}s"
            f"{' · TIMEOUT' if result['timed_out'] else ''}\n"
            f"Output-ZIP: {zip_uri or '— (siehe Sync-Prefix)'}\n"
            + (f"Delta-Sync: {synced_to} ({len(changed)} Dateien, {sync_bytes / 1e6:.2f} MB)\n" if synced_to else "")
            + f"\n--- STDOUT ---\n{result['stdout']}\n--- STDERR ---\n{result['stderr']}"
        ),
        "workarounds": trace,
    }


def run_command_job(
    job_dir: Path,
    command: str,
    files_zip: str | None,
    use_gpu: bool,
    timeout: int,
    sync_prefix: str = "",
    actor: Actor | None = None,
) -> tuple[Path | None, dict[str, Any]]:
    final: dict[str, Any] = {}
    for evt in run_command_job_stream(job_dir, command, files_zip, use_gpu, timeout, sync_prefix, actor=actor):
        if evt.get("done"):
            final = evt
    return final.get("out_zip"), final["result"]
