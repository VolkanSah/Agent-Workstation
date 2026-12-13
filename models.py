"""Dynamische Modell-Registry & Speicher-Lebenszyklus (KEINE hardcodierte Modell-Whitelist!).

Warum dynamisch statt fester Liste:
Agenten sollen sagen können „lade jetzt FLUX / Wan / Qwen-Image / mein Checkpoint“ – ohne dass jemand
vorher Code editieren muss. `inspect_model()` liest deshalb zur Laufzeit:
  1. `model_index.json` -> `_class_name` (z. B. FluxPipeline, WanPipeline, StableDiffusionXLPipeline)
  2. `HfApi.model_info(files_metadata=True)` -> Summe der `.safetensors`-Dateien -> realistischer RAM-Guard
  3. Klassenauflösung ausschließlich auf `DiffusionPipeline`-Subklassen aus `diffusers`
     (`trust_remote_code` ist aus Sicherheitsgründen NIE implizit aktiv; nur explizites Owner-Opt-in).

Cold / Warm / Hot:
  - `cold`: Gewichte mussten heruntergeladen/von Disk gelesen und auf CPU geladen werden.
  - `warm`: Pipeline lag bereits im CPU-RAM-Cache (0 Download/Load-Zeit).
  - `hot`: Pipeline liegt auf einer Dedicated GPU bereits im VRAM (auf ZeroGPU immer CPU-resident außerhalb Bursts).

Sicherheit: Eigene Checkpoints/LoRAs/Filter (lokale `modules/`-Pfade, private Repos) sind Owner-only.
Gäste im Showcase haben ohnehin keinen Modell-Ladezugriff (`exec_owner_only`).
"""
from __future__ import annotations

import ctypes
import gc
import json
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import patch

from limits import available_container_ram_bytes, is_zerogpu, memory_breakdown, runtime_mode
from runtime_config import Actor, get_config, get_logger, get_secrets, scrub
from storage import AccessDeniedError, get_store, mount_root, safe_relpath

log = get_logger("models")

# Nur Start-Vorschläge für leere Konfigurationen – KEINE Sperrliste!
DEFAULT_SUGGESTIONS = (
    "black-forest-labs/FLUX.1-schnell",
    "stabilityai/sdxl-turbo",
)

_CACHE_LOCK = threading.RLock()
_MODEL_LOCKS: dict[str, threading.RLock] = {}
_LOADING: dict[str, float] = {}
_PIPE_CACHE: "OrderedDict[str, Any]" = OrderedDict()
_PIPE_META: dict[str, dict[str, Any]] = {}
_INSPECT_CACHE: dict[str, tuple[float, "ModelSpec"]] = {}
INSPECT_TTL_S = 300.0

VIDEO_CLASS_HINTS = ("wan", "video", "ltx", "cogvideo", "hunyuanvideo", "svd", "animatediff", "mochi", "allegro", "cosmos")


@dataclass(frozen=True)
class ModelSpec:
    model_id: str
    family: str               # "flux" | "sdxl" | "sd15" | "qwen" | "wan" | "generic"
    modality: str             # "image" | "video"
    pipeline_class: str       # z. B. "WanPipeline" oder "AutoPipelineForText2Image"
    single_file: str | None   # lokaler Pfad oder HF-Dateipfad (.safetensors)
    repo_id: str
    weight_bytes: int         # bekannte Safetensors-Gesamtgröße (0 = unbekannt)
    est_ram_gb: float
    is_private_repo: bool
    owner_only: bool
    notes: list[str] = field(default_factory=list)


def _model_lock(model_id: str) -> threading.RLock:
    with _CACHE_LOCK:
        lock = _MODEL_LOCKS.get(model_id)
        if lock is None:
            lock = threading.RLock()
            _MODEL_LOCKS[model_id] = lock
        return lock


def _family_from(model_id: str, class_name: str, family_hint: str = "") -> str:
    if family_hint and family_hint not in {"auto", ""}:
        return family_hint
    low = f"{model_id} {class_name}".lower()
    for key, fam in (
        ("qwen-image", "qwen"),
        ("qwenimage", "qwen"),
        ("flux", "flux"),
        ("wan", "wan"),
        ("sdxl", "sdxl"),
        ("xl-base", "sdxl"),
        ("pony", "sdxl"),
        ("illustrious", "sdxl"),
        ("stablediffusionxl", "sdxl"),
    ):
        if key in low:
            return fam
    if "stablediffusionpipeline" in low or "sd15" in low or "1-5" in low:
        return "sd15"
    return "generic"


def inspect_model(model_id: str, family_hint: str = "", force_refresh: bool = False) -> ModelSpec:
    """Ermittelt Pipeline-Klasse, Modalität & Gewichtsgröße dynamisch vom HF-Hub (oder lokalem Mount)."""
    mid = (model_id or "").strip()
    if not mid:
        raise ValueError("Leere model_id / Empty model_id.")
    if ".." in mid or mid.startswith(("/proc", "/etc", "/sys", "/dev")):
        raise AccessDeniedError("Ungültiger Modellpfad / Invalid model path.")

    cache_key = f"{mid}|{family_hint}"
    now = time.monotonic()
    with _CACHE_LOCK:
        hit = _INSPECT_CACHE.get(cache_key)
        if hit and not force_refresh and (now - hit[0]) < INSPECT_TTL_S:
            return hit[1]

    low = mid.lower()
    repo_id = mid
    single_file: str | None = None
    is_local_mount_file = mid.startswith(("modules/", "home/", "backups/")) and mid.endswith((".safetensors", ".ckpt"))

    if "::" in mid:
        repo_id, single_file = mid.split("::", 1)
        single_file = safe_relpath(single_file)
    elif is_local_mount_file:
        single_file = safe_relpath(mid)
        repo_id = ""
    elif mid.startswith("https://huggingface.co/") and mid.endswith(".safetensors"):
        parts = mid.split("/resolve/", 1)
        if len(parts) != 2:
            raise ValueError("HF-Datei-URL muss `/resolve/` enthalten / Expected /resolve/ in HF file URL.")
        repo_id = parts[0].split("huggingface.co/", 1)[1]
        rev_and_file = parts[1].split("/", 1)
        single_file = safe_relpath(rev_and_file[1] if len(rev_and_file) == 2 else rev_and_file[0])

    class_name = ""
    weight_bytes = 0
    private_repo = False
    notes: list[str] = []

    if is_local_mount_file:
        lp = mount_root() / str(single_file)
        if not lp.is_file():
            raise FileNotFoundError(f"Lokaler Checkpoint nicht im Bucket gefunden / Not found: {single_file}")
        weight_bytes = lp.stat().st_size
        class_name = "StableDiffusionXLPipeline"
        notes.append("Lokaler Single-File-Checkpoint aus Bucket-Mount.")
    elif repo_id:
        from huggingface_hub import HfApi, hf_hub_download
        from huggingface_hub.utils import EntryNotFoundError, RepositoryNotFoundError

        api = HfApi(token=get_secrets().hf_token)
        try:
            info = api.model_info(repo_id, files_metadata=True)
            private_repo = bool(getattr(info, "private", False))
            for sib in info.siblings or []:
                if sib.rfilename.endswith(".safetensors") and sib.size:
                    weight_bytes += int(sib.size)
        except RepositoryNotFoundError as exc:
            raise FileNotFoundError(f"HF-Modellrepo nicht gefunden oder nicht freigegeben: {repo_id}") from exc
        except Exception as exc:  # noqa: BLE001
            notes.append(f"model_info teilweise nicht lesbar: {type(exc).__name__}")

        if not single_file:
            try:
                mi_path = hf_hub_download(repo_id=repo_id, filename="model_index.json", token=get_secrets().hf_token)
                mi = json.loads(Path(mi_path).read_text("utf-8"))
                class_name = str(mi.get("_class_name") or "")
            except EntryNotFoundError:
                notes.append("Kein model_index.json – nutze AutoPipelineForText2Image / Single-File Fallback.")
            except Exception as exc:  # noqa: BLE001
                notes.append(f"model_index.json: {type(exc).__name__}")

    low_cls = f"{class_name} {mid}".lower()
    modality = "video" if any(h in low_cls for h in VIDEO_CLASS_HINTS) else "image"
    if family_hint in {"video", "image"}:
        modality = family_hint
        family_hint = ""
    if not class_name:
        class_name = "StableDiffusionXLPipeline" if single_file else "AutoPipelineForText2Image"

    family = _family_from(mid, class_name, family_hint)
    fallback_gb = {"flux": 26.0, "qwen": 44.0, "wan": 18.0, "sdxl": 9.0, "sd15": 5.0, "generic": 14.0}[family]
    if weight_bytes > 0:
        # Safetensors auf Disk sind praktisch unkomprimiert (fp16/bf16); +15 % für Overhead/Tokenizer/Aktivierungen
        est_ram_gb = (weight_bytes / 1e9) * 1.15
        if runtime_mode() == "cpu":
            est_ram_gb *= 2.0  # float32-Upcast auf CPU-only Spaces verdoppelt fp16-Gewichte
    else:
        est_ram_gb = fallback_gb

    owner_only = bool(is_local_mount_file or single_file or private_repo)
    spec = ModelSpec(
        model_id=mid,
        family=family,
        modality=modality,
        pipeline_class=class_name,
        single_file=single_file,
        repo_id=repo_id,
        weight_bytes=weight_bytes,
        est_ram_gb=round(max(2.0, est_ram_gb), 2),
        is_private_repo=private_repo,
        owner_only=owner_only,
        notes=notes,
    )
    with _CACHE_LOCK:
        _INSPECT_CACHE[cache_key] = (now, spec)
    return spec


def check_model_access(spec: ModelSpec, actor: Actor | None) -> None:
    if actor is None or not actor.can_execute:
        raise AccessDeniedError("Modell-Laden ist Owner-only / Model loading is owner-only.")
    if spec.owner_only and not actor.is_owner:
        raise AccessDeniedError("Eigene/private Checkpoints sind Owner-only / Private checkpoints are owner-only.")


def resolve_pipeline_class(spec: ModelSpec) -> Any:
    import diffusers
    from diffusers import DiffusionPipeline

    cls = getattr(diffusers, spec.pipeline_class, None)
    if cls is None:
        # Fallback für neuere Umbenennungen in diffusers
        cls = diffusers.AutoPipelineForText2Video if spec.modality == "video" else diffusers.AutoPipelineForText2Image
        log.info("Klasse %s nicht direkt in diffusers -> Fallback %s", spec.pipeline_class, cls.__name__)
    if not (isinstance(cls, type) and issubclass(cls, DiffusionPipeline)):
        raise ValueError(f"Klasse {spec.pipeline_class} ist keine erlaubte DiffusionPipeline – abgelehnt.")
    return cls


def _sweep_zerogpu_refs(module_ids: set[int]) -> int:
    removed = 0
    try:
        import sys

        target_mods = [m for name, m in list(sys.modules.items()) if name.startswith("spaces.zero") and m is not None]
        for mod in set(target_mods):
            for attr, val in list(vars(mod).items()):
                if attr.startswith("__"):
                    continue
                try:
                    if isinstance(val, dict) and val:
                        dead = [k for k in list(val.keys()) if id(k) in module_ids or id(val[k]) in module_ids]
                        for k in dead:
                            val.pop(k, None)
                            removed += 1
                    elif isinstance(val, (set, list)) and val:
                        keep = [x for x in val if id(x) not in module_ids]
                        if len(keep) != len(val):
                            removed += len(val) - len(keep)
                            if isinstance(val, set):
                                val.clear()
                                val.update(keep)
                            else:
                                val[:] = keep
                except Exception:  # noqa: BLE001
                    continue
    except Exception:  # noqa: BLE001
        pass
    return removed


def _malloc_trim() -> bool:
    try:
        libc = ctypes.CDLL("libc.so.6")
        libc.malloc_trim.argtypes = [ctypes.c_size_t]
        libc.malloc_trim.restype = ctypes.c_int
        libc.malloc_trim(0)
        return True
    except Exception:  # noqa: BLE001
        return False


def _release_pipe(pipe: Any) -> int:
    module_ids: set[int] = {id(pipe)}
    try:
        for comp in getattr(pipe, "components", {}).values():
            if hasattr(comp, "modules"):
                for sub in comp.modules():
                    module_ids.add(id(sub))
                    try:
                        for p in sub.parameters(recurse=False):
                            module_ids.add(id(p))
                    except Exception:  # noqa: BLE001
                        pass
    except Exception:  # noqa: BLE001
        pass
    for hook_name in ("unload_lora_weights", "maybe_free_model_hooks"):
        try:
            if hasattr(pipe, hook_name):
                getattr(pipe, hook_name)()
        except Exception:  # noqa: BLE001
            pass
    try:
        for name in list(getattr(pipe, "components", {}).keys()):
            try:
                setattr(pipe, name, None)
            except Exception:  # noqa: BLE001
                pass
        for attr in ("_all_hooks", "_execution_device", "config"):
            if hasattr(pipe, attr):
                try:
                    setattr(pipe, attr, None)
                except Exception:  # noqa: BLE001
                    pass
    except Exception:  # noqa: BLE001
        pass
    return _sweep_zerogpu_refs(module_ids)


def _resolve_single_file(spec: ModelSpec, token: str | None) -> str:
    sf = spec.single_file
    if not sf:
        return ""
    local_candidate = mount_root() / sf
    if local_candidate.is_file():
        return str(local_candidate)
    from huggingface_hub import hf_hub_download

    return hf_hub_download(repo_id=spec.repo_id, filename=sf, token=token)


def apply_loras(pipe: Any, loras: list[dict[str, Any]] | None, actor: Actor | None, trace: list[dict[str, Any]] | None = None) -> list[str]:
    if not loras:
        return []
    if actor is None or not actor.is_owner:
        raise AccessDeniedError("Eigene LoRAs sind Owner-only / Custom LoRAs are owner-only.")
    token = get_secrets().hf_token
    names: list[str] = []
    weights: list[float] = []
    for idx, item in enumerate(loras[:4]):
        src = str(item.get("source") or "").strip()
        scale = float(item.get("scale", 1.0))
        if not src:
            continue
        adapter_name = f"lora_{idx}"
        local_path = mount_root() / safe_relpath(src)
        if local_path.is_file():
            pipe.load_lora_weights(str(local_path.parent), weight_name=local_path.name, adapter_name=adapter_name)
        elif "::" in src:
            repo_id, fname = src.split("::", 1)
            pipe.load_lora_weights(repo_id, weight_name=safe_relpath(fname), adapter_name=adapter_name, token=token)
        else:
            pipe.load_lora_weights(src, adapter_name=adapter_name, token=token)
        names.append(adapter_name)
        weights.append(max(0.0, min(2.0, scale)))
    if names and hasattr(pipe, "set_adapters"):
        pipe.set_adapters(names, adapter_weights=weights)
    if names and trace is not None:
        trace.append({"code": "loras_stacked", "de": f"{len(names)} LoRA(s) geladen & gewichtet", "en": f"Stacked {len(names)} LoRA adapter(s)"})
    return names


def check_prompt_filter(prompt: str, filter_name: str = "default") -> None:
    rules_path = mount_root() / "modules" / "filters" / f"{safe_relpath(filter_name)}.json"
    if not rules_path.is_file():
        rules_path = mount_root() / "modules" / "filters" / "prompt_rules.json"
    if not rules_path.is_file():
        return
    try:
        rules = json.loads(rules_path.read_text("utf-8"))
        if not rules.get("enabled", True):
            return
        for pat in rules.get("block_regex", []):
            if re.search(str(pat), prompt, flags=re.IGNORECASE):
                raise PermissionError("[FILTER] Prompt von Filterregel blockiert / Prompt blocked by filter rule.")
    except PermissionError:
        raise
    except Exception as exc:  # noqa: BLE001
        log.debug("Prompt-Filter ignoriert: %s", scrub(exc))


def check_image_filter(image: Any, filter_name: str = "default") -> None:
    hook_path = mount_root() / "modules" / "filters" / "image_filter.py"
    if not hook_path.is_file():
        return
    ns: dict[str, Any] = {}
    exec(compile(hook_path.read_text("utf-8"), str(hook_path), "exec"), ns)
    fn = ns.get("check_image")
    if callable(fn):
        ok, reason = fn(image)
        if not ok:
            raise PermissionError(f"[FILTER] Bild von Filter blockiert / Image blocked by filter: {scrub(reason)}")


def loaded_model_ids() -> list[str]:
    with _CACHE_LOCK:
        return list(_PIPE_CACHE.keys())


def model_status() -> dict[str, Any]:
    with _CACHE_LOCK:
        return {
            "cached": list(_PIPE_CACHE.keys()),
            "details": {k: dict(_PIPE_META.get(k, {})) for k in _PIPE_CACHE},
            "loading": {k: round(time.monotonic() - ts, 1) for k, ts in _LOADING.items()},
            "max_cached": get_config().max_cached_models,
        }


def preload_image_model(
    model_id: str,
    actor: Actor | None = None,
    loras: list[dict[str, Any]] | None = None,
    family_hint: str = "",
) -> dict[str, Any]:
    spec = inspect_model(model_id, family_hint=family_hint)
    check_model_access(spec, actor)
    trace: list[dict[str, Any]] = []
    mode = runtime_mode()

    lock = _model_lock(spec.model_id)
    with lock:
        with _CACHE_LOCK:
            if spec.model_id in _PIPE_CACHE:
                _PIPE_CACHE.move_to_end(spec.model_id)
                pipe = _PIPE_CACHE[spec.model_id]
                if loras:
                    apply_loras(pipe, loras, actor, trace)
                dev = str(getattr(pipe, "device", None) or _PIPE_META.get(spec.model_id, {}).get("device", "cpu"))
                run_mode = "hot" if dev.startswith("cuda") and not is_zerogpu() else "warm"
                return {
                    "model": spec.model_id,
                    "family": spec.family,
                    "modality": spec.modality,
                    "pipeline_class": spec.pipeline_class,
                    "run_mode": run_mode,
                    "cached": True,
                    "elapsed_seconds": 0.0,
                    "download_load_s": 0.0,
                    "workarounds": trace,
                }

            avail_gb = available_container_ram_bytes(include_reclaimable=True) / 1e9
            need_gb = spec.est_ram_gb * 1.1
            if avail_gb < need_gb:
                raise MemoryError(
                    f"Zu wenig Container-RAM für `{spec.model_id}` ({spec.pipeline_class}): "
                    f"~{need_gb:.1f} GB benötigt (Gewichte {spec.weight_bytes / 1e9:.1f} GB), {avail_gb:.1f} GB frei. "
                    "Erst /unload_models oder Cleanup."
                )
            trace.append(
                {
                    "code": "ram_guard_ok",
                    "de": f"Container-RAM geprüft: {avail_gb:.1f} GB frei für geschätzte {spec.est_ram_gb:.1f} GB",
                    "en": f"Container RAM checked: {avail_gb:.1f} GB free for est. {spec.est_ram_gb:.1f} GB",
                }
            )
            _LOADING[spec.model_id] = time.monotonic()

        t0 = time.perf_counter()
        try:
            import torch

            PipeCls = resolve_pipeline_class(spec)
            if mode == "cpu":
                dtype = torch.float32
            elif spec.family in {"flux", "qwen", "wan"} or spec.modality == "video":
                dtype = torch.bfloat16
            else:
                dtype = torch.float16

            source = _resolve_single_file(spec, get_secrets().hf_token) if spec.single_file else spec.repo_id
            extra: dict[str, Any] = {}
            if spec.family == "sdxl" and not spec.single_file and dtype == torch.float16:
                extra["variant"] = "fp16"

            token = get_secrets().hf_token

            def _load(variant_kw: dict[str, Any]) -> Any:
                kw: dict[str, Any] = {"low_cpu_mem_usage": True, **variant_kw}
                if token:
                    kw["token"] = token
                if spec.single_file:
                    if Path(source).is_file():
                        kw.pop("token", None)
                    return PipeCls.from_single_file(source, torch_dtype=dtype, **kw)
                try:
                    return PipeCls.from_pretrained(spec.repo_id, dtype=dtype, **kw)
                except TypeError:
                    return PipeCls.from_pretrained(spec.repo_id, torch_dtype=dtype, **kw)

            # Worker-Thread-Falle: Gradio-Threads haben keine ZeroGPU-TLS-Emulation -> CUDA beim CPU-Load maskieren.
            with patch("torch.cuda.is_available", return_value=False), patch("torch.cuda.device_count", return_value=0):
                try:
                    pipe = _load(extra)
                except (OSError, ValueError):
                    if extra.get("variant"):
                        pipe = _load({})
                    else:
                        raise
            trace.append(
                {
                    "code": "cuda_masked_cpu_preload",
                    "de": f"Cold Load ({spec.pipeline_class}) mit maskiertem CUDA (0 GPU-Sekunden)",
                    "en": f"Cold load ({spec.pipeline_class}) with CUDA masked (0 GPU seconds)",
                }
            )
            pipe.set_progress_bar_config(disable=True)
            apply_loras(pipe, loras, actor, trace)
            target = "cpu"
            if mode == "dedicated-gpu" and torch.cuda.is_available():
                pipe.to("cuda")
                target = "cuda"
            load_s = round(time.perf_counter() - t0, 2)

            with _CACHE_LOCK:
                _PIPE_CACHE[spec.model_id] = pipe
                _PIPE_CACHE.move_to_end(spec.model_id)
                _PIPE_META[spec.model_id] = {
                    "family": spec.family, "modality": spec.modality, "pipeline_class": spec.pipeline_class,
                    "device": target, "dtype": str(dtype), "loaded_at": time.time(), "download_load_s": load_s,
                }
                evicted: list[str] = []
                while len(_PIPE_CACHE) > get_config().max_cached_models:
                    old_id, old_pipe = _PIPE_CACHE.popitem(last=False)
                    evicted.append(old_id)
                    _PIPE_META.pop(old_id, None)
                    _release_pipe(old_pipe)
                    del old_pipe
                if evicted:
                    gc.collect()
                    _malloc_trim()
                    trace.append(
                        {
                            "code": "lru_evicted",
                            "de": f"LRU-Limit ({get_config().max_cached_models}): {', '.join(evicted)} entladen",
                            "en": f"LRU limit ({get_config().max_cached_models}): evicted {', '.join(evicted)}",
                        }
                    )
            return {
                "model": spec.model_id,
                "family": spec.family,
                "modality": spec.modality,
                "pipeline_class": spec.pipeline_class,
                "run_mode": "hot" if target == "cuda" else "cold",
                "cached": False,
                "device": target,
                "dtype": str(dtype),
                "elapsed_seconds": load_s,
                "download_load_s": load_s,
                "workarounds": trace,
            }
        finally:
            with _CACHE_LOCK:
                _LOADING.pop(spec.model_id, None)


def unload_image_models() -> dict[str, Any]:
    mb_before = memory_breakdown()
    with _CACHE_LOCK:
        skipped = list(_LOADING.keys())
        items = list(_PIPE_CACHE.items())
        _PIPE_CACHE.clear()
        _PIPE_META.clear()

    refs_removed = 0
    for _, pipe in items:
        refs_removed += _release_pipe(pipe)
        del pipe

    gc.collect()
    gc.collect()
    trimmed = _malloc_trim()
    try:
        import torch

        if torch.cuda.is_available() and not is_zerogpu():
            torch.cuda.empty_cache()
    except Exception:  # noqa: BLE001
        pass

    mb_after = memory_breakdown()
    freed_gib = round((int(mb_before["anon_bytes"]) - int(mb_after["anon_bytes"])) / (1024**3), 2)
    workarounds = [
        {"code": "hooks_and_refs_released", "de": f"LoRAs/Hooks/Submodul-Referenzen gelöst ({refs_removed} Registry-Refs)", "en": f"Released LoRAs/hooks/submodule refs ({refs_removed} registry refs)"},
        {"code": "gc_and_malloc_trim", "de": "gc.collect() + glibc malloc_trim(0)" if trimmed else "gc.collect()", "en": "gc.collect() + glibc malloc_trim(0)" if trimmed else "gc.collect()"},
    ]
    return {
        "unloaded": len(items),
        "skipped_loading": skipped,
        "heap_before_gib": mb_before["anon_gib"],
        "heap_after_gib": mb_after["anon_gib"],
        "heap_freed_gib": freed_gib,
        "file_cache_gib": mb_after["file_cache_gib"],
        "workarounds": workarounds,
    }


def get_cached_pipe(model_id: str) -> Any:
    with _CACHE_LOCK:
        pipe = _PIPE_CACHE.get(model_id)
        if pipe is not None:
            _PIPE_CACHE.move_to_end(model_id)
        return pipe


def get_pipe_meta(model_id: str) -> dict[str, Any]:
    with _CACHE_LOCK:
        return dict(_PIPE_META.get(model_id, {}))


def model_inference_lock(model_id: str) -> threading.RLock:
    return _model_lock(model_id)


def mark_emulated_cuda_ready(model_id: str, expected_pipe: Any) -> None:
    """Backend-only state update after root-thread ZeroGPU CUDA emulation.

    Never accept a Gradio-supplied model ID as proof of a loaded GPU pipe.
    """
    with _CACHE_LOCK:
        if _PIPE_CACHE.get(model_id) is not expected_pipe:
            raise RuntimeError("cached model changed before emulated CUDA placement")
        _PIPE_META[model_id]["device"] = "cuda-emulated"

