"""Agent Workstation – zweisprachig (DE/EN), portabel für ZeroGPU / Dedicated GPU / CPU-only.

Sicherheitsarchitektur (Kurzfassung – Details in docs/SECURITY.md):
1. Einmaliger `os.environ`-Bootstrap -> `SecretBox` + Purge der App-Secrets. Kindprozesse: Allowlist-Env.
2. Fail-closed Build: `with gr.Blocks()` läuft einmal global für ALLE Besucher. Initiale `value=` enthalten
   deshalb NUR neutrale öffentliche Defaults – keine Owner-Pfade, Modelle, Favoriten oder Mount-Infos.
3. Verify-First-Load: `demo.load()` prüft `gr.OAuthProfile` (HF-OIDC `sub`) serverseitig; erst danach werden
   private Werte, Admin-Controls und laufende Owner-Jobs (Attach/Stop) in einem Roundtrip sichtbar.
4. JEDER Event-Listener (auch `api_name=False`, `select`, `change`, `tick`) läuft durch `@guarded(...)`
   und leitet die Rolle pro Aufruf frisch ab – niemals aus `gr.State`.
5. Lokale Worker-Mailbox ohne Privkey im Space (`mailbox.py`).
"""
from __future__ import annotations

import os

for _k, _v in {
    "HF_HOME": "/tmp/hf_home",
    "HF_HUB_CACHE": "/tmp/hf_home/hub",
    "HF_MODULES_CACHE": "/tmp/hf_modules",
    "MPLCONFIGDIR": "/tmp/matplotlib",
    "XDG_CACHE_HOME": "/tmp/xdg_cache",
    "GRADIO_ANALYTICS_ENABLED": "False",
}.items():
    os.environ.setdefault(_k, _v)

from runtime_config import bootstrap_from_env  # noqa: E402

SERVER_CFG = bootstrap_from_env()

import html  # noqa: E402
import json  # noqa: E402
import time  # noqa: E402
import zipfile  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any, Callable, Iterator  # noqa: E402

import gradio as gr  # noqa: E402

from i18n import DEFAULT_LANG, resolve_language, tr  # noqa: E402
from jobregistry import attach_job, list_jobs_for, stop_job  # noqa: E402
from limits import effective_cpus, gpu_requires_double_lock, hardware_profile, runtime_mode  # noqa: E402
from mailbox import (  # noqa: E402
    get_proposal,
    list_proposals,
    poll_signed_job,
    propose_job,
    report_job_result,
    require_worker_auth,
    submit_signed_envelope,
)
from models import DEFAULT_SUGGESTIONS, inspect_model, loaded_model_ids  # noqa: E402
from runtime_config import (  # noqa: E402
    Actor,
    VISITOR_ACTOR,
    audit_denied,
    get_config,
    get_logger,
    recent_audit,
    resolve_actor,
    scrub,
)
from security_guard import guarded  # noqa: E402
from hub_core.owner_monitor import owner_monitor  # noqa: E402
from hub_core.model_manager import startup_stage, status as model_stage_status  # noqa: E402
from storage import (  # noqa: E402
    DEFAULT_CONFIG,
    PUBLIC_ROOT,
    AccessDeniedError,
    UnsafePathError,
    disk_free_info,
    ensure_free_space,
    get_store,
    local_root,
    make_thumbnail,
    safe_relpath,
    sanitize_config,
)
from taskmgr import (  # noqa: E402
    PROC_HEADER_KEYS,
    TASKMGR_CSS,
    active_workload_count,
    container_metrics,
    hardware_html,
    header_html,
    instances_html,
    kill_process,
    pid_for_selected_row,
    process_rows,
)
from workers import (  # noqa: E402
    OUTPUT_LIMIT,
    blender_render_job_stream,
    ensure_portable_blender,
    find_blender,
    generate_image_job,
    preload_image_model,
    run_command_job_stream,
    system_info,
    unload_image_models,
)

log = get_logger("app")
# Backend-owned opt-in stage runs at module root, before Gradio Blocks exist.
_MODEL_STAGE = startup_stage()

CPUS = effective_cpus()
DOUBLE_LOCK_REQUIRED = gpu_requires_double_lock()
TAIL_CHARS_UI = 14000
LANG_PREF_CHOICES = [("Auto (Browser)", "auto"), ("Deutsch", "de"), ("English", "en")]
SORT_CHOICES = [("Kategorie / Category", "category"), ("CPU %", "cpu"), ("RAM / PSS", "mem")]
FAMILY_CHOICES = ["", "flux", "sdxl", "sd15", "qwen", "wan"]
JOB_COLS = ["job_id", "kind", "status", "run_mode", "pct", "elapsed_s", "title"]

# FAIL-CLOSED BOOT DEFAULTS: exakt öffentliche Werte, niemals STATE["cfg"] in initiale Komponenten backen!
PUBLIC_BOOT_CFG: dict[str, Any] = dict(DEFAULT_CONFIG)

store = get_store()
STATE: dict[str, Any] = {"cfg": store.load_config()}
_UI_SETTING_INPUTS: list[Any] = []
_UI_SETTINGS_MSG: Any = None
_BINDINGS: list[tuple[Any, Callable[[str], dict[str, Any]]]] = []
_LAST_FILE_PATHS: list[str] = []
_LAST_JOB_IDS: list[str] = []
_SHOWCASE_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}


# ============================================================================
# i18n-Bindings & Fehlerformatierung (immer gescrubbt)
# ============================================================================
def bind(component: Any, key: str, prop: str = "label") -> Any:
    _BINDINGS.append((component, lambda lang, k=key, p=prop: {p: tr(k, lang, cpus=CPUS)}))
    return component


def bind_fn(component: Any, fn: Callable[[str], dict[str, Any]]) -> Any:
    _BINDINGS.append((component, fn))
    return component


def i18n_components() -> list[Any]:
    return [c for c, _ in _BINDINGS]


def i18n_updates(lang: str) -> list[Any]:
    return [gr.update(**fn(lang)) for _, fn in _BINDINGS]


def _norm_lang(lang: str | None) -> str:
    return lang if lang in {"de", "en"} else DEFAULT_LANG


def format_exc(exc: BaseException) -> str:
    parts = [f"{type(exc).__name__}: {exc}"]
    seen = {id(exc)}
    cause = exc.__cause__ or exc.__context__
    while cause is not None and id(cause) not in seen and len(parts) < 4:
        seen.add(id(cause))
        parts.append(f"{type(cause).__name__}: {cause}")
        cause = cause.__cause__ or cause.__context__
    return scrub(" <- ".join(parts))


def _locked_msg(reason: str, lang: str = DEFAULT_LANG) -> str:
    if reason in {"blender_demo_disabled"}:
        return tr("guest_demo_off", lang)
    if reason == "exec_owner_only":
        return tr("showcase_ro_msg", lang) if get_config().showcase_active else tr("owner_only_msg", lang)
    return tr("owner_only_msg", lang)


def check_gpu_gate(session_unlock: bool, confirm_gpu: bool, lang: str, actor: Actor, is_guest_gpu: bool = False) -> str | None:
    cfg = get_config()
    if not cfg.allow_gpu:
        return tr("gpu_env_disabled", lang)
    if not actor.can_execute and not (is_guest_gpu and actor.is_hf_logged_in and actor.can_demo_blender):
        return tr("showcase_ro_msg", lang) if cfg.showcase_active else tr("owner_only_msg", lang)
    if is_guest_gpu and not actor.is_hf_logged_in:
        return tr("guest_gpu_needs_login", lang)
    mode = runtime_mode()
    if mode == "cpu":
        return tr("no_gpu_on_instance", lang)
    if mode == "zerogpu" or DOUBLE_LOCK_REQUIRED or is_guest_gpu:
        if not (bool(session_unlock) and bool(confirm_gpu)):
            return tr("gpu_locked_msg", lang)
    return None


def render_trace(trace: list[dict[str, Any]] | None, lang: str) -> str:
    if not trace:
        return ""
    items = []
    for step in trace:
        txt = step.get("de" if lang == "de" else "en") or step.get("text") or step.get("code", "")
        items.append(f"<li><code>{html.escape(str(step.get('code', '')))}</code> – {html.escape(scrub(txt))}</li>")
    return f'<div class="job-trace"><b>{html.escape(tr("job_trace_title", lang))}</b><ol>{"".join(items)}</ol></div>'


def _parse_loras(loras_json: str | None) -> list[dict[str, Any]]:
    raw = (loras_json or "").strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
        if not isinstance(data, list):
            raise ValueError("JSON muss eine Liste sein / must be a list")
        return [x for x in data if isinstance(x, dict)][:4]
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"Ungültiges LoRA-JSON / Invalid LoRA JSON: {format_exc(exc)}") from exc


def _model_choices(actor: Actor) -> list[str]:
    if not actor.is_owner:
        return list(DEFAULT_SUGGESTIONS)
    favs = [str(x) for x in STATE["cfg"].get("favorite_models", []) if str(x).strip()]
    cur = str(STATE["cfg"].get("image_model") or "").strip()
    mods_file = store._mount_file("modules/models.json") if store.mount_active else None
    if mods_file and mods_file.is_file():
        try:
            extra = json.loads(mods_file.read_text("utf-8"))
            if isinstance(extra, list):
                favs.extend(str(x) for x in extra if isinstance(x, str))
        except Exception:  # noqa: BLE001
            pass
    out: list[str] = []
    for m in [cur, *favs, *loaded_model_ids(), *DEFAULT_SUGGESTIONS]:
        if m and m not in out:
            out.append(m)
    return out[:16]


# ============================================================================
# Health & Task-Manager Handler (alle @guarded!)
# ============================================================================
def _loaded_models() -> list[str]:
    return loaded_model_ids()


def render_header(lang: str, unlocked: bool, actor: Actor) -> str:
    return header_html(
        lang=lang,
        session_unlock=bool(unlocked) and (actor.can_execute or actor.is_hf_logged_in),
        gpu_env_disabled=not get_config().allow_gpu,
        double_lock_required=DOUBLE_LOCK_REQUIRED,
        mount_active=store.mount_active,
        mount_path=store.mount_path or "",
        public_ok=bool(store.public_mount_active or store.public_api_ready or store.mount_active),
        public_dedicated=store.has_dedicated_public(),
        blender_bin=find_blender(),
        loaded_models=_loaded_models(),
        actor=actor,
    )


def health_payload(lang: str = DEFAULT_LANG, unlocked: bool = False, actor: Actor = VISITOR_ACTOR) -> dict[str, Any]:
    sys_info = system_info()
    if not actor.is_owner:
        sys_info = {
            "runtime_mode": sys_info["runtime_mode"],
            "effective_cpus": sys_info["effective_cpus"],
            "effective_ram_gib": sys_info["effective_ram_gib"],
            "space_flavor": sys_info["space_flavor"],
            "blender_available": bool(sys_info.get("blender_bin")),
            "showcase_active": get_config().showcase_active,
        }
    payload: dict[str, Any] = {
        "role": actor.role,
        "auth_via": actor.auth_via if actor.is_owner else "none",
        "system": sys_info,
        "metrics": container_metrics() if actor.is_owner else {},
        "gpu_lock": {
            "env_disabled": not get_config().allow_gpu,
            "double_lock_required": DOUBLE_LOCK_REQUIRED,
            "session_unlocked": bool(unlocked) if (actor.is_owner or actor.is_hf_logged_in) else False,
            "runtime_mode": runtime_mode(),
        },
    }
    if actor.is_owner:
        payload["storage"] = store.status()
        payload["disk"] = disk_free_info()
        payload["config"] = STATE["cfg"]
        payload["server_config"] = get_config().as_public_dict()
        if get_config().is_dev:
            payload["access_audit_tail"] = recent_audit()[-20:]
    return payload


def tm_snapshot_dict(
    only_workloads: bool = False,
    sort_by: str = "category",
    limit: int = 40,
    category: str = "all",
    lang: str = DEFAULT_LANG,
    actor: Actor = VISITOR_ACTOR,
) -> dict[str, Any]:
    procs = process_rows(only_workloads=only_workloads, sort_by=sort_by, limit=limit, category=category, lang=lang, actor=actor)
    hw = hardware_profile()
    m = container_metrics()
    base: dict[str, Any] = {
        "role": actor.role,
        "debug_mode": get_config().debug_mode if actor.is_owner else "false",
        "hardware": hw if actor.is_owner else {
            "runtime_mode": hw["runtime_mode"],
            "container": {"cpus": hw["container"]["cpus"], "ram_gib": hw["container"]["ram_gib"]},
            "zero_gpu_slice": "large (48 GB)" if hw["runtime_mode"] == "zerogpu" else None,
        },
        "metrics": m if actor.is_owner else {"cpu_pct": m["cpu_pct"], "effective_cpus": m["effective_cpus"]},
        "active_workloads": active_workload_count() if actor.is_owner else len(procs),
        "gpu_lock": {"env_disabled": not get_config().allow_gpu, "double_lock_required": DOUBLE_LOCK_REQUIRED},
        "processes": procs,
        "my_jobs": list_jobs_for(actor, include_finished=False),
    }
    if actor.is_owner:
        from taskmgr import instance_summary

        base.update(
            {
                "blender_bin": find_blender(),
                "loaded_models": _loaded_models(),
                "storage": store.status(),
                "disk": disk_free_info(),
                "instances": instance_summary() if actor.can_view_instances else [],
            }
        )
    return base


@guarded("owner", on_deny=lambda reason, actor: {"ok": False, "error": "access_denied"})
def ui_hub_owner_monitor(
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> dict[str, Any]:
    """A read-only migration bridge: old guard AND new core must authorize."""
    result = owner_monitor(_actor, jobs=list_jobs_for(_actor, include_finished=True),
                           audit_events=recent_audit())
    result["model_stage"] = model_stage_status()
    return result


@guarded("public")
def ui_health(
    session_unlock: bool = False,
    lang: str = DEFAULT_LANG,
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> dict[str, Any]:
    return health_payload(_norm_lang(lang), session_unlock, _actor)


@guarded("public")
def ui_tm_snapshot(
    lang: str = DEFAULT_LANG,
    only_workloads: bool = False,
    sort_by: str = "category",
    limit: int = 40,
    category: str = "all",
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> dict[str, Any]:
    return tm_snapshot_dict(only_workloads, sort_by, limit, category, _norm_lang(lang), _actor)


@guarded("public")
def ui_list_processes(
    only_workloads: bool = False,
    sort_by: str = "category",
    limit: int = 40,
    lang: str = DEFAULT_LANG,
    category: str = "all",
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> dict[str, Any]:
    lang = _norm_lang(lang)
    rows = process_rows(only_workloads=only_workloads, sort_by=sort_by, limit=limit, category=category, lang=lang, actor=_actor)
    return {"headers": [tr(k, lang) for k in PROC_HEADER_KEYS], "data": rows}


@guarded("public")
def ui_list_my_jobs(
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> list[dict[str, Any]]:
    return list_jobs_for(_actor, include_finished=True)


@guarded("self_job", on_deny=lambda r, a: {"ok": False, "error": "[LOCKED] denied"})
def ui_attach_job(
    job_id: str,
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> dict[str, Any]:
    return attach_job(job_id, _actor)


@guarded("self_job", on_deny=lambda r, a: {"ok": False, "message": "[LOCKED] denied"})
def ui_stop_job(
    job_id: str,
    confirm: bool = False,
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> dict[str, Any]:
    if not confirm:
        audit_denied("stop_job", _actor, "missing_confirm")
        return {"ok": False, "message": "[ABORTED] confirm=True erforderlich / confirm=True required."}
    return stop_job(job_id, _actor)


# ============================================================================
# Modelle (dynamisch!) & Bild-/Video-Studio
# ============================================================================
@guarded("public")
def ui_inspect_model(
    model_id: str,
    family_hint: str = "",
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> dict[str, Any]:
    try:
        spec = inspect_model(model_id, family_hint=family_hint)
        if spec.owner_only and not _actor.is_owner:
            return {"ok": False, "error": "[LOCKED] Private/lokale Checkpoints sind nicht öffentlich einsehbar."}
        return {
            "ok": True,
            "model_id": spec.model_id,
            "family": spec.family,
            "modality": spec.modality,
            "pipeline_class": spec.pipeline_class,
            "single_file": bool(spec.single_file),
            "weight_gb": round(spec.weight_bytes / 1e9, 2),
            "est_ram_gb": spec.est_ram_gb,
            "owner_only": spec.owner_only,
            "notes": spec.notes,
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": format_exc(exc)}


@guarded("exec", on_deny=lambda r, a: _locked_msg(r))
def ui_preload_model(
    model_id: str,
    lang: str = DEFAULT_LANG,
    loras_json: str = "",
    family_hint: str = "",
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> str:
    lang = _norm_lang(lang)
    try:
        ensure_free_space()
        loras = _parse_loras(loras_json)
        res = preload_image_model(model_id, actor=_actor, loras=loras, family_hint=family_hint)
        if res.get("cached"):
            return f"[OK] `{model_id}` bereits resident / already resident (run_mode={res['run_mode']}, 0 GPU-s)."
        return (
            f"[OK] `{model_id}` ({res['pipeline_class']}, {res['modality']}) vorgeladen / preloaded "
            f"({res['elapsed_seconds']:.1f}s, run_mode={res['run_mode']}, 0 GPU-s)."
        )
    except Exception as exc:  # noqa: BLE001
        return f"[FEHLER / ERROR] {format_exc(exc)}"


@guarded("owner", on_deny=lambda r, a: (_locked_msg(r), gr.update(), gr.update()))
def ui_unload_models(
    lang: str = DEFAULT_LANG,
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> tuple[str, str, str]:
    lang = _norm_lang(lang)
    try:
        res = unload_image_models()
        msg = tr(
            "unload_detail", lang, count=res["unloaded"], before=res["heap_before_gib"],
            after=res["heap_after_gib"], freed=res["heap_freed_gib"], cache=res["file_cache_gib"],
        )
        return msg, render_header(lang, False, _actor), hardware_html(lang, find_blender(), _loaded_models(), store.status(), _actor)
    except Exception as exc:  # noqa: BLE001
        return f"[FEHLER / ERROR] {format_exc(exc)}", gr.update(), gr.update()


@guarded("exec", on_deny=lambda r, a: (None, None, _locked_msg(r), ""))
def ui_generate_image(
    prompt: str,
    model_id: str,
    negative_prompt: str = "",
    width: int = 512,
    height: int = 512,
    steps: int = 2,
    guidance: float = 0.0,
    seed: float = -1,
    session_unlock: bool = False,
    confirm_gpu: bool = False,
    lang: str = DEFAULT_LANG,
    loras_json: str = "",
    filter_name: str = "default",
    family_hint: str = "",
    num_frames: int = 1,
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> tuple[str | None, str | None, str, str]:
    lang = _norm_lang(lang)
    gate_err = check_gpu_gate(session_unlock, confirm_gpu, lang, _actor)
    if gate_err:
        return None, None, gate_err, ""
    if not prompt or not prompt.strip():
        return None, None, tr("err_no_prompt", lang), ""
    job_dir = store.actor_work_dir(_actor, "gen")
    try:
        loras = _parse_loras(loras_json)
        poster, video_path, meta = generate_image_job(
            job_dir=job_dir, model_id=model_id or DEFAULT_CONFIG["image_model"], prompt=prompt.strip(),
            negative_prompt=negative_prompt or "", width=int(width), height=int(height),
            steps=int(steps), guidance=float(guidance), seed=int(seed), actor=_actor,
            loras=loras, filter_name=filter_name or "default", family_hint=family_hint, num_frames=int(num_frames),
        )
        sub = "videos" if video_path else "images"
        durable_base = f"{_actor.home_prefix}/{sub}/{job_dir.name}"
        poster_uri = store.upload_file(poster, f"{durable_base}/{poster.name}", actor=_actor)
        th = make_thumbnail(poster, max_px=384)
        if th:
            store.upload_file(th, f"{durable_base}/{th.name}", actor=_actor)
            store.upload_file(th, f"{_actor.home_prefix}/latest_image_thumb.jpg", actor=_actor)
        store.upload_file(poster, f"{_actor.home_prefix}/latest_image.png", actor=_actor)
        video_uri = ""
        if video_path:
            video_uri = store.upload_file(video_path, f"{durable_base}/{video_path.name}", actor=_actor)
            store.upload_file(video_path, f"{_actor.home_prefix}/latest_video.mp4", actor=_actor)
        store.upload_file(job_dir / "meta.json", f"{durable_base}/meta.json", actor=_actor)
        primary_file = video_path or poster
        meta.update(
            {
                "uri": video_uri or poster_uri,
                "poster_uri": poster_uri,
                "durable_prefix": durable_base,
                "file": str(primary_file),
                "latest_alias": f"{_actor.home_prefix}/latest_video.mp4" if video_path else f"{_actor.home_prefix}/latest_image.png",
            }
        )
        store.log_job("generate_video" if video_path else "generate_image", "ok", meta, actor=_actor)
        return str(poster), str(primary_file), json.dumps(meta, indent=2, ensure_ascii=False), render_trace(meta.get("workarounds"), lang)
    except Exception as exc:  # noqa: BLE001
        err = format_exc(exc)
        store.log_job("generate_image", "error", {"job_id": job_dir.name, "error": err[:500]}, actor=_actor)
        return None, None, f"[FEHLER / ERROR] {err}", ""


# ============================================================================
# Blender-Lab (Owner unbegrenzt, Showcase-Gast mit AST-Sandbox & harten Caps)
# ============================================================================
# Generator-Guard macht bereits `yield res` -> on_deny liefert das Tupel direkt (KEIN iter([...]) im Output!).
@guarded("blender_demo", on_deny=lambda r, a: ([], None, _locked_msg(r), "", {}))
def ui_blender_render(
    script_code: str,
    assets_zip: str | None = None,
    samples: int = 32,
    device: str = "CPU",
    resolution_pct: int = 100,
    frame_start: float = 1,
    frame_end: float = 1,
    session_unlock: bool = False,
    confirm_gpu: bool = False,
    lang: str = DEFAULT_LANG,
    collect_metrics: bool = False,
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> Iterator[tuple[Any, Any, str, str, Any]]:
    lang = _norm_lang(lang)
    wants_gpu = str(device).upper() != "CPU"
    if wants_gpu:
        gate_err = check_gpu_gate(session_unlock, confirm_gpu, lang, _actor, is_guest_gpu=not _actor.is_owner)
        if gate_err:
            yield [], None, gate_err, "", {}
            return
    job_dir = store.actor_work_dir(_actor, "blend")
    zip_src = assets_zip.name if hasattr(assets_zip, "name") else assets_zip
    timeout = (20 if not _actor.is_owner else 110) if wants_gpu else 600
    try:
        for evt in blender_render_job_stream(
            job_dir=job_dir, script_code=script_code or DEMO_SCENE, assets_zip=zip_src,
            samples=int(samples), device=device, resolution_pct=int(resolution_pct),
            frame_start=int(frame_start), frame_end=int(frame_end), timeout=timeout,
            actor=_actor, collect_metrics=bool(collect_metrics),
        ):
            trace_md = render_trace(evt.get("workarounds"), lang)
            if not evt.get("done"):
                live_txt = f"[{evt.get('phase')}] {evt.get('detail', '')}\n\n{evt.get('log', '')}"
                yield gr.update(), gr.update(), live_txt[-TAIL_CHARS_UI:], trace_md, gr.update()
                continue
            result, meta, renders = evt["result"], evt["meta"], evt["renders"]
            has_frames = bool(renders)
            status = "ok" if (result["returncode"] == 0 and has_frames and not result.get("timed_out")) else "error"
            store.log_job("blender_render", status, {**meta, "device": device, "threads": result.get("threads")}, actor=_actor)
            if meta.get("ephemeral"):
                dest_line = "Storage: ephemeral demo · flüchtig / no bucket write · ZIP: Download-Button\n"
            else:
                dest_line = f"ZIP: {meta['uri']}\nBucket: {meta['durable_prefix']}/\n"
            # Exit 0 allein bedeutet NICHT, dass ein Bild existiert: Blender kann nach SIGTERM
            # sauber mit 0 enden. Ein 1-KB-ZIP enthält dann nur das Skript – die Galerie bleibt leer.
            no_frames_note = (
                ("[FEHLER] Kein Frame erzeugt. Render vor Abschluss beendet oder Ausgabe fehlgeschlagen. "
                 "Das ZIP enthält dann nur Skript/Teildaten; bitte Log prüfen und ggf. mit 8–32 Samples erneut versuchen.\n"
                 if lang == "de" else
                 "[ERROR] No frame produced. Render ended before completion or output failed. "
                 "The ZIP then contains only script/partial data; check the log and try 8–32 samples if needed.\n")
                if not has_frames else ""
            )
            header_line = (
                f"{no_frames_note}Exit: {result['returncode']} · Device: {device} · Threads: {result.get('threads')} · "
                f"Duration: {meta.get('duration_s')}s · Requested GPU: {meta.get('requested_gpu_duration_s')}s"
                f"{' · TIMEOUT (Gruppe beendet)' if result.get('timed_out') else ''}\n"
                f"{dest_line}Renders: {len(renders)}\n\n"
            )
            yield (
                [str(r) for r in renders[:OUTPUT_LIMIT]], str(evt["zip_path"]),
                # Statuszeile immer behalten; nur das lange Blender-Log von hinten kürzen.
                header_line + evt["log"][-max(0, TAIL_CHARS_UI - len(header_line)):], trace_md, meta.get("metrics") or {},
            )
    except Exception as exc:  # noqa: BLE001
        err = format_exc(exc)
        store.log_job("blender_render", "error", {"job_id": job_dir.name, "error": err[:500]}, actor=_actor)
        partial = ""
        for log_name in ("stdout.log", "stderr.log", "render.log"):
            p = job_dir / log_name
            if p.is_file():
                partial += f"\n--- {log_name} (tail) ---\n" + scrub(p.read_text("utf-8", errors="replace")[-3000:])
        yield [], None, f"[FEHLER / ERROR] {err}{partial}"[-TAIL_CHARS_UI:], "", {}


@guarded("exec", on_deny=lambda r, a: _locked_msg(r))
def ui_install_blender(
    lang: str = DEFAULT_LANG,
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> str:
    lang = _norm_lang(lang)
    try:
        ensure_free_space(1.5)
        path = ensure_portable_blender()
        return tr("blender_ready", lang, path=path)
    except Exception as exc:  # noqa: BLE001
        return tr("blender_fail", lang, err=format_exc(exc))


# ============================================================================
# Generischer Task-Runner (Owner-only, Live-Log & Delta-Sync)
# ============================================================================
def _ui_run(
    command: str, files_zip: str | None, timeout: int, sync_prefix: str, use_gpu: bool,
    session_unlock: bool, confirm_gpu: bool, lang: str, collect_metrics: bool, actor: Actor,
) -> Iterator[tuple[Any, str, str, Any]]:
    lang = _norm_lang(lang)
    if use_gpu:
        gate_err = check_gpu_gate(session_unlock, confirm_gpu, lang, actor)
        if gate_err:
            yield None, gate_err, "", {}
            return
    if not command or not command.strip():
        yield None, tr("err_no_cmd", lang), "", {}
        return
    job_dir = store.actor_work_dir(actor, "gpu" if use_gpu else "cpu")
    zip_src = files_zip.name if hasattr(files_zip, "name") else files_zip
    kind = "run_gpu" if use_gpu else "run_cpu"
    try:
        for evt in run_command_job_stream(
            job_dir=job_dir, command=command, files_zip=zip_src, use_gpu=use_gpu,
            timeout=int(timeout), sync_prefix=sync_prefix or "", actor=actor, collect_metrics=bool(collect_metrics),
        ):
            trace_md = render_trace(evt.get("workarounds"), lang)
            if not evt.get("done"):
                yield gr.update(), evt.get("log", "")[-TAIL_CHARS_UI:], trace_md, gr.update()
                continue
            result, meta = evt["result"], evt["meta"]
            status = "ok" if result["returncode"] == 0 and not result.get("timed_out") else "error"
            store.log_job(kind, status, meta, actor=actor)
            out_zip = str(evt["out_zip"]) if evt.get("out_zip") else None
            yield out_zip, evt["log"][-TAIL_CHARS_UI:], trace_md, meta.get("metrics") or {}
    except Exception as exc:  # noqa: BLE001
        err = format_exc(exc)
        store.log_job(kind, "error", {"job_id": job_dir.name, "error": err[:500]}, actor=actor)
        yield None, f"[FEHLER / ERROR] {err}", "", {}


@guarded("exec", on_deny=lambda r, a: (None, _locked_msg(r), "", {}))
def ui_run_cpu(
    command: str,
    files_zip: str | None = None,
    timeout: int = 120,
    sync_prefix: str = "",
    lang: str = DEFAULT_LANG,
    collect_metrics: bool = False,
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> Iterator[tuple[Any, str, str, Any]]:
    yield from _ui_run(command, files_zip, timeout, sync_prefix, False, False, False, lang, collect_metrics, _actor)


@guarded("exec", on_deny=lambda r, a: (None, _locked_msg(r), "", {}))
def ui_run_gpu(
    command: str,
    files_zip: str | None = None,
    timeout: int = 60,
    sync_prefix: str = "",
    session_unlock: bool = False,
    confirm_gpu: bool = False,
    lang: str = DEFAULT_LANG,
    collect_metrics: bool = False,
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> Iterator[tuple[Any, str, str, Any]]:
    yield from _ui_run(command, files_zip, timeout, sync_prefix, True, session_unlock, confirm_gpu, lang, collect_metrics, _actor)


# ============================================================================
# Dateien, Vorschau, Publish, Verlauf & Retention
# ============================================================================
@guarded("public")
def ui_list_files(
    prefix: str = "",
    lang: str = DEFAULT_LANG,
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> dict[str, Any]:
    global _LAST_FILE_PATHS
    lang = _norm_lang(lang)
    try:
        eff_prefix = prefix or ("home/owner/" if _actor.is_owner else f"{PUBLIC_ROOT}/")
        rows = store.list_outputs(eff_prefix, limit=80, actor=_actor)
        _LAST_FILE_PATHS = [str(r[0]) for r in rows]
        return {"headers": [tr("col_path", lang), tr("col_size", lang), tr("col_source", lang)], "data": rows}
    except (UnsafePathError, AccessDeniedError) as exc:
        audit_denied("list_files", _actor, type(exc).__name__)
        return {"headers": [tr("col_path", lang), tr("col_size", lang), tr("col_source", lang)], "data": []}


@guarded("public")
def ui_fetch_file(
    remote_path: str,
    lang: str = DEFAULT_LANG,
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> tuple[str | None, str]:
    lang = _norm_lang(lang)
    if not remote_path:
        return None, tr("no_remote_path", lang)
    try:
        got, clean = store.fetch_to_temp(remote_path, actor=_actor)
        if got:
            return str(got), tr("loaded_from", lang, path=clean)
        return None, tr("not_found", lang, path=clean, err=store.last_error or "—")
    except (UnsafePathError, AccessDeniedError) as exc:
        audit_denied("fetch_file", _actor, type(exc).__name__)
        return None, f"[LOCKED] {tr('owner_only_msg', lang)}"


@guarded("public")
def ui_list_tree(
    prefix: str = "",
    depth: int = 2,
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> list[dict[str, Any]]:
    try:
        return store.list_tree(prefix=prefix, depth=int(depth), actor=_actor)
    except (UnsafePathError, AccessDeniedError):
        audit_denied("list_tree", _actor, "path_denied")
        return []


@guarded("public")
def ui_preview_path(
    remote_path: str,
    lang: str = DEFAULT_LANG,
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> tuple[Any, Any, Any, str]:
    lang = _norm_lang(lang)
    if not remote_path:
        return gr.update(visible=False), gr.update(visible=False), gr.update(visible=False), tr("no_remote_path", lang)
    try:
        got, clean = store.fetch_to_temp(remote_path, actor=_actor)
        if got is None:
            return gr.update(visible=False), gr.update(visible=False), gr.update(visible=False), tr("not_found", lang, path=clean, err="—")
        suffix = got.suffix.lower()
        meta_txt = f"`{clean}` · {got.stat().st_size / 1e6:.2f} MB"
        if suffix in {".png", ".jpg", ".jpeg", ".webp"}:
            return gr.update(value=str(got), visible=True), gr.update(visible=False), gr.update(value=str(got), visible=True), meta_txt
        if suffix in {".glb", ".gltf", ".obj"}:
            return gr.update(visible=False), gr.update(value=str(got), visible=True), gr.update(value=str(got), visible=True), meta_txt
        if suffix in {".json", ".log", ".txt", ".py", ".md"} and got.stat().st_size < 2 * 1024 * 1024:
            content = scrub(got.read_text("utf-8", errors="replace"))[:12000]
            return gr.update(visible=False), gr.update(visible=False), gr.update(value=str(got), visible=True), f"{meta_txt}\n\n```\n{content}\n```"
        return gr.update(visible=False), gr.update(visible=False), gr.update(value=str(got), visible=True), meta_txt
    except (UnsafePathError, AccessDeniedError):
        audit_denied("preview_path", _actor, "path_denied")
        return gr.update(visible=False), gr.update(visible=False), gr.update(visible=False), _locked_msg("owner_only", lang)


@guarded("owner", on_deny=lambda r, a: _locked_msg(r))
def ui_publish_file(
    remote_path: str,
    make_public: bool = True,
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> str:
    lang = resolve_language(STATE["cfg"].get("language"), None)
    try:
        uri = store.set_public(remote_path, bool(make_public), actor=_actor)
        return f"{tr('published_ok' if make_public else 'unpublished_ok', lang)}: {scrub(uri)}"
    except Exception as exc:  # noqa: BLE001
        return f"[FEHLER / ERROR] {format_exc(exc)}"


@guarded("public")
def ui_job_rows(
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> list[list[str]]:
    return store.job_rows(actor=_actor, limit=50)


@guarded("public")
def ui_sync_jobs(
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> list[list[str]]:
    store.sync_jobs(actor=_actor)
    return store.job_rows(actor=_actor, limit=50)


@guarded("owner", on_deny=lambda r, a: {"error": _locked_msg(r, "en")})
def ui_cleanup_storage(
    keep_last: int = 30,
    max_age_hours: float = 24.0,
    include_bucket: bool = True,
    confirm: bool = False,
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> dict[str, Any]:
    try:
        return store.cleanup_storage(
            keep_last=int(keep_last), max_age_hours=float(max_age_hours),
            include_bucket=bool(include_bucket), confirm=bool(confirm), actor=_actor,
        )
    except Exception as exc:  # noqa: BLE001
        return {"error": format_exc(exc)}


@guarded("owner", on_deny=lambda r, a: {"error": _locked_msg(r, "en")})
def ui_cleanup_public(
    prefix: str = "gallery/",
    older_than_hours: float = 0.0,
    confirm: bool = False,
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> dict[str, Any]:
    """Owner/Agent-Retention NUR im Public-Bucket (Default Dry-Run; Kern-Tutorial bleibt geschützt)."""
    try:
        return store.cleanup_public(
            prefix=prefix, older_than_hours=float(older_than_hours), confirm=bool(confirm), actor=_actor
        )
    except Exception as exc:  # noqa: BLE001
        audit_denied("cleanup_public", _actor, type(exc).__name__)
        return {"error": format_exc(exc), "dry_run": True, "removed": 0}


# ============================================================================
# Showcase-Tutorial (öffentlich, ausschließlich aus public_showcase_files/)
# ============================================================================
def _showcase_data() -> dict[str, Any]:
    if _SHOWCASE_CACHE["data"] is None or (time.monotonic() - _SHOWCASE_CACHE["ts"]) > 30.0:
        _SHOWCASE_CACHE["data"] = store.showcase_content()
        _SHOWCASE_CACHE["ts"] = time.monotonic()
    return _SHOWCASE_CACHE["data"]


@guarded("public")
def ui_showcase_content(
    step: int = 0,
    lang: str = DEFAULT_LANG,
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> dict[str, Any]:
    data = _showcase_data()
    steps = data.get("steps", [])
    idx = max(0, min(int(step or 0), max(0, len(steps) - 1)))
    cur = steps[idx] if steps else {}
    lang = _norm_lang(lang)
    return {
        "enabled": get_config().showcase_active,
        "step": idx,
        "total_steps": len(steps),
        "title": (data.get("title") or {}).get(lang, "Showcase"),
        "step_title": (cur.get("title") or {}).get(lang, ""),
        "markdown": cur.get("markdown", ""),
        "has_scene": bool(cur.get("has_scene")),
        "role": _actor.role,
        "hf_logged_in": _actor.is_hf_logged_in,
        "limits": {
            "anon": {"samples": get_config().guest_anon_max_samples, "max_px": get_config().guest_anon_max_px, "cpu_s": get_config().guest_anon_cpu_s},
            "logged_in": {"samples": get_config().guest_auth_max_samples, "max_px": get_config().guest_auth_max_px, "cpu_s": get_config().guest_auth_cpu_s, "gpu_s": get_config().guest_auth_gpu_s},
        },
    }


@guarded("public")
def ui_showcase_load_scene(
    step: int = 1,
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> Any:
    steps = _showcase_data().get("steps", [])
    idx = max(0, min(int(step or 0), max(0, len(steps) - 1)))
    code = steps[idx].get("scene_code") if 0 <= idx < len(steps) else None
    return gr.update(value=code) if code else gr.update()


# ============================================================================
# Lokale Worker-Mailbox (KEIN Privkey im Space!)
# ============================================================================
def _as_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        return json.loads(raw)
    return {}


@guarded("owner", on_deny=lambda r, a: {"ok": False, "error": _locked_msg(r, "en")})
def ui_propose_job(
    proposal_json: str,
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> dict[str, Any]:
    try:
        return propose_job(_as_dict(proposal_json), _actor)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": format_exc(exc)}


@guarded("owner", on_deny=lambda r, a: {"ok": False, "error": _locked_msg(r, "en")})
def ui_get_proposal(
    proposal_id: str,
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> dict[str, Any]:
    return get_proposal(proposal_id, _actor)


@guarded("owner", on_deny=lambda r, a: {"ok": False, "error": _locked_msg(r, "en")})
def ui_submit_signed_envelope(
    proposal_id: str,
    envelope_json: str,
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> dict[str, Any]:
    try:
        return submit_signed_envelope(proposal_id, _as_dict(envelope_json), _actor)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": format_exc(exc)}


@guarded("public", on_deny=lambda r, a: {"ok": False, "error": "denied"})
def ui_poll_signed_job(
    worker: str,
    wait_s: float = 10.0,
    request: gr.Request | None = None,
    profile: gr.OAuthProfile | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> dict[str, Any]:
    if not require_worker_auth(request):
        audit_denied("poll_signed_job", _actor, "bad_worker_token")
        return {"ok": False, "error": "[LOCKED] Ungültiger oder fehlender AGENT_WORKER_TOKEN."}
    return poll_signed_job(worker, wait_s=wait_s)


@guarded("public", on_deny=lambda r, a: {"ok": False, "error": "denied"})
def ui_report_job_result(
    proposal_id: str,
    status: str,
    job_sha256: str = "",
    receipt_json: str = "",
    request: gr.Request | None = None,
    profile: gr.OAuthProfile | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> dict[str, Any]:
    if not require_worker_auth(request):
        audit_denied("report_job_result", _actor, "bad_worker_token")
        return {"ok": False, "error": "[LOCKED] Ungültiger oder fehlender AGENT_WORKER_TOKEN."}
    try:
        return report_job_result(proposal_id, status, job_sha256=job_sha256, receipt=_as_dict(receipt_json) or None)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": format_exc(exc)}


# ============================================================================
# Einstellungen & Backup (Owner-only)
# ============================================================================
SETTING_KEYS = [
    "image_model", "image_steps", "image_guidance", "image_width", "image_height", "language",
    "blender_samples", "blender_device", "blender_resolution_pct", "auto_upload_outputs", "bucket_prefix",
]
INT_KEYS = {"image_steps", "image_width", "image_height", "blender_samples", "blender_resolution_pct"}


def _apply_settings(*values: Any, push: bool = True) -> dict[str, Any]:
    cfg = dict(STATE["cfg"])
    for k, v in zip(SETTING_KEYS, values):
        if k in INT_KEYS:
            cfg[k] = int(v)
        elif k == "image_guidance":
            cfg[k] = float(v)
        elif k == "auto_upload_outputs":
            cfg[k] = bool(v)
        elif k == "bucket_prefix":
            cfg[k] = safe_relpath(str(v)) or "home/owner"
        else:
            cfg[k] = v
    STATE["cfg"] = store.save_config(cfg, push=push)
    return STATE["cfg"]


def _settings_values(actor: Actor = VISITOR_ACTOR) -> list[Any]:
    src = STATE["cfg"] if actor.is_owner else PUBLIC_BOOT_CFG
    return [src.get(k, DEFAULT_CONFIG[k]) for k in SETTING_KEYS]


@guarded("owner", on_deny=lambda r, a: _locked_msg(r, "en"))
def ui_save_settings(
    image_model: str = DEFAULT_CONFIG["image_model"],
    image_steps: int = DEFAULT_CONFIG["image_steps"],
    image_guidance: float = DEFAULT_CONFIG["image_guidance"],
    image_width: int = DEFAULT_CONFIG["image_width"],
    image_height: int = DEFAULT_CONFIG["image_height"],
    language: str = DEFAULT_CONFIG["language"],
    blender_samples: int = DEFAULT_CONFIG["blender_samples"],
    blender_device: str = DEFAULT_CONFIG["blender_device"],
    blender_resolution_pct: int = DEFAULT_CONFIG["blender_resolution_pct"],
    auto_upload_outputs: bool = DEFAULT_CONFIG["auto_upload_outputs"],
    bucket_prefix: str = DEFAULT_CONFIG["bucket_prefix"],
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> str:
    try:
        cfg = _apply_settings(
            image_model, image_steps, image_guidance, image_width, image_height, language,
            blender_samples, blender_device, blender_resolution_pct, auto_upload_outputs, bucket_prefix, push=True,
        )
        if cfg["image_model"] and cfg["image_model"] not in cfg.get("favorite_models", []):
            cfg["favorite_models"] = [cfg["image_model"], *cfg.get("favorite_models", [])][:8]
            STATE["cfg"] = store.save_config(cfg, push=True)
        store.sync_jobs(actor=_actor)
        lang = resolve_language(cfg.get("language"), None)
        if store.mount_active and store.dataset_repo:
            return tr("saved_mount_ds", lang, mount=store.mount_path)
        if store.mount_active:
            return tr("saved_mount", lang, mount=store.mount_path)
        if store.token:
            return tr("saved_api", lang)
        return tr("saved_tmp", lang)
    except Exception as exc:  # noqa: BLE001
        return f"[FEHLER / ERROR] {format_exc(exc)}"


@guarded("public")
def ui_reload_settings(
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> list[Any]:
    if not _actor.is_owner:
        audit_denied("reload_settings", _actor, "owner_only")
        # Liefert neutrale Default-Werte statt privater Konfiguration (Output-Länge identisch!)
        lang = DEFAULT_LANG
        vals = [gr.update(value=v) for v in _settings_values(VISITOR_ACTOR)]
        owned = {id(c) for c in [*_UI_SETTING_INPUTS, _UI_SETTINGS_MSG]}
        others = [gr.update(**fn(lang)) for c, fn in _BINDINGS if id(c) not in owned]
        return [*vals, gr.update(value=_locked_msg("owner_only", lang)), *others]
    STATE["cfg"] = store.load_config()
    lang = resolve_language(STATE["cfg"].get("language"), None)
    val_updates = [gr.update(value=v) for v in _settings_values(_actor)]
    msg_update = gr.update(value=tr("reloaded", lang))
    owned = {id(c) for c in [*_UI_SETTING_INPUTS, _UI_SETTINGS_MSG]}
    other_updates = [gr.update(**fn(lang)) for c, fn in _BINDINGS if id(c) not in owned]
    return [*val_updates, msg_update, *other_updates]


def _ALL_RELOAD_TARGETS() -> list[Any]:
    owned = {id(c) for c in [*_UI_SETTING_INPUTS, _UI_SETTINGS_MSG]}
    return [*_UI_SETTING_INPUTS, _UI_SETTINGS_MSG, *[c for c, _ in _BINDINGS if id(c) not in owned]]


def build_agents_md() -> str:
    cfg = STATE["cfg"]
    st = store.status()
    hw = hardware_profile()
    cont = hw["container"]
    host = hw["host"]
    scfg = get_config()
    on_space = bool(scfg.space_id)
    space_id = scfg.space_id or "<INPUT_SPACE_ID>"
    stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    if on_space:
        mode_str = hw["runtime_mode"]
        cpus_str = str(cont["cpus"])
        hw_block = (
            f"- Modus: **{hw['runtime_mode']}** (Flavor `{hw['space_flavor']}`) · CPU: `{hw['cpu_model']}`\n"
            f"- **Nutzbar (Container):** **{cont['cpus']} vCPUs** (cgroup `{cont['cpu_max_file']}`), "
            f"**{cont['ram_gib']:.1f} GiB RAM** (`{cont['memory_max_file']}`), Disk-Quota **{cont['disk_quota_gb']} GB**\n"
            f"- **Gesamt-Host:** {host['cpus']} Threads, {host['ram_gib']:.1f} GiB RAM -> NIEMALS als Thread-/RAM-Budget "
            f"nutzen, wenn `cgroup_limited={cont['cgroup_limited']}`!"
        )
    else:
        mode_str = "<AUTO_RUNTIME_MODE>"
        cpus_str = "<AUTO_EFFECTIVE_CPUS>"
        hw_block = (
            "- Werte werden zur Laufzeit automatisch aus `cgroup` gelesen (`/health`, `/tm_snapshot`) – "
            "im Space-Backup (`/export_backup`) stehen hier die echten Live-Werte der Instanz.\n"
            "- Modus: `<AUTO_RUNTIME_MODE>` (`zerogpu` | `dedicated-gpu` | `cpu`) · CPU: `<AUTO_CPU_MODEL>`\n"
            "- **Nutzbar (Container):** `<AUTO_EFFECTIVE_CPUS>` vCPUs, `<AUTO_EFFECTIVE_RAM_GIB>` GiB RAM, "
            "Disk-Quota `<AUTO_DISK_QUOTA_GB>` GB\n"
            "- **Gesamt-Host:** `<AUTO_HOST_THREADS>` Threads / `<AUTO_HOST_RAM_GIB>` GiB -> NIEMALS als Budget nutzen, "
            "solange `cgroup_limited=True`!"
        )
    return f"""# AGENTS.md – Space Briefing / Regeln für Agenten (DE / EN)
<!-- Updated: {stamp} -->

Space: `{space_id}` · Client: `agent_client.py` (34 APIs; `AGENT_SPACE_ID=<INPUT_SPACE_ID>`, Ed25519 lokal ODER `AGENT_OWNER_KEY=<INPUT_OWNER_KEY>`) · MCP: `mcp_server.py` (30 Tools)

## Harte Regeln / Hard Rules
1. **Keine GPU ohne explizite Freigabe / No GPU without explicit approval:**
   `/generate_image`, `/run_gpu` und `/blender_render` (Device != CPU) benötigen auf ZeroGPU
   `session_unlock=True` **UND** `confirm_gpu=True` (plus Server `AGENT_ALLOW_GPU != 0`). Vorher IMMER den Nutzer fragen!
   Modus: `runtime_mode="{mode_str}"`. Standard ist **CPU** (`/run_cpu`, Blender `device="CPU"` mit {cpus_str} Threads = 0 GPU-Kosten).
2. **Änderungen nur per Pull Request / Changes via PR only (Safe-Mode):**
   Niemals direkt auf `main` pushen und keinen Space-Restart auslösen (`create_commit(..., create_pr=True)`).
   Ohne explizites Code-Go des Nutzers wird nicht editiert.
3. **Rollen & Jeder Listener ist API / Roles & every listener is an API:**
   Owner = HF-OIDC `gr.OAuthProfile["sub"]` (gepinnt in `bucket_rules/owner_identity.json` oder `AGENT_OWNER_SUB`),
   lokale Ed25519-Signatur (`X-Agent-Signature` gegen `AGENT_APPROVER_PUBKEY`) oder optional `X-Agent-Owner-Key`.
   `request.username` ist bei HF-OAuth LEER – niemals nutzen! Rolle pro Aufruf frisch ableiten, nie aus `gr.State`.
   Shell, Modell-Laden, Settings, Cleanup & Publish sind Owner-only (außer explizitem `AGENT_GUEST_CAN_EXECUTE=1`).
   Showcase-Gäste dürfen NUR gecaptes Blender (`blender_demo` mit AST-Szenebau-Allowlist + Alias-Auflösung + Restricted Builtins);
   Gast-GPU nur mit HF-Login (eigene ZeroGPU-Quota des Gasts!). Ohne `AGENT_GUEST_CAN_EXECUTE=1` schreiben Gast-Demos **0 Bytes
   in Buckets**: Frames/ZIP/3D-Preview gehen nur flüchtig an den Browser; das Gast-Joblog ist ein lokaler Ring (≤20, ohne Fehlertext).
4. **Doppel-Bucket & Public-Schreibschutz / Dual bucket & public write guard:**
   `public_showcase_files/<key>` routet auf den dedizierten **weltlesbaren** Public-Bucket (`AGENT_PUBLIC_MOUNT_PATH=/public_files`,
   `<user>/public_showcase_files`; Fallback `<privat>/public_showcase_files/<key>` ohne zweiten Bucket).
   Schreiben/Veröffentlichen (`/publish_file` → `gallery/<sha8>_<name>`, max. `AGENT_PUBLIC_MAX_FILE_MB=64`, Secret-Dateinamen blockiert)
   und Säubern (`/cleanup_public`) NUR als Owner/Agent. Niemals Secrets, private Client-Pfade oder NSFW-Outputs veröffentlichen!
   Aufräumen immer erst Dry-Run: `/cleanup_storage` (privat `/tmp` + `agent/`/`btmp/`, rührt Public nie an) bzw.
   `/cleanup_public(prefix="gallery/", older_than_hours=0.0, confirm=False)` (`manifest.json`, `index.html`, `steps/` immer geschützt, max. 200/Lauf).
5. **API immer mit Keyword-Argumenten / Always use keyword args:**
   - **0 Parameter / zero-arg:** `/list_jobs`, `/sync_jobs`, `/reload_settings`, `/list_my_jobs` (kein `lang=` mitschicken!).
   - **UI-Grenzen / bounds:** `limit` 5–100 · `width/height` 256–2048 (64er) · `steps` 1–50 · `guidance` 0–15 (0,5er) ·
     `samples` 1–2048 · `resolution_pct` 10–200 (10er) · `timeout` 10–600 (10er) · `num_frames` 1–81 · `seed=-1` = Zufall.
   - **Gradio 6:** Dataframes kommen als Dict → Zeilen in `ret["data"]` auspacken.
6. **Dynamische Modelle (Bild & Video):**
   Keine Whitelist! `/inspect_model(model_id)` liest `model_index.json` (`_class_name`) + Gewichtsgrößen vom Hub.
   `/preload_model` lädt auf CPU (`run_mode=cold` beim ersten Mal, `warm` bei Cache-Hit, `hot` im Dedicated-VRAM); `/generate_image` erkennt
   Video-Pipelines (Wan etc.) automatisch und legt `.mp4` + Poster ab. Eigene `.safetensors`/LoRAs/Filter = Owner-only.
7. **Lokaler Worker / Private Keys niemals im Space:**
   Proposals für lokale Dateiänderungen laufen über `/propose_job` → lokales Diff-Review & Ed25519-Signatur →
   `/submit_signed_envelope` → lokaler Worker pollt `/poll_signed_job` (`AGENT_WORKER_TOKEN`) und verifiziert gegen `PUBKEY`.
   Der Space hält KEINEN Privkey. Keine Tokens/Secrets in Dateien, Backups, PRs, URLs oder Logs (`runtime_config.scrub()`).
8. **Kein OpenAI-Support / No OpenAI support:** Ausschließlich offene Standards (MCP + `gradio_client`).

## Hardware (Gesamt-Host vs. nutzbarer Container)
{hw_block}
- RAM: **Heap (`anon`)** = App/Modelle · **Page-Cache (`file`)** = freigebbar (kein Modell-Leak!).
- Details: `docs/LIMITS.md` · Sicherheit: `docs/SECURITY.md` · Regeln: `docs/RULES.md` · Changelog: `CHANGELOG.md` · Client/MCP: `docs/MCP.md`

## Endpunkte / API Endpoints (34 APIs – alle CPU, außer markiert **GPU**)
- `/health`, `/tm_snapshot`, `/list_processes`, `/list_my_jobs`, `/attach_job`, `/stop_job`, `/kill_process` (CPU). UI-Stop-Button: Job-Zeile wählen → Confirm stop → Stop; außerhalb Queue, Actor/PGID bleiben serverseitig geprüft.
- `/inspect_model`, `/preload_model`, `/unload_models` (CPU, RAM-Guard + LRU, Unload meldet Heap vorher/nachher)
- `/generate_image` (**GPU**): dynamische Bild- & Video-Pipelines (FLUX/SDXL/Qwen/Wan/Single-File + LoRAs/Filter)
- `/install_blender` (CPU): SHA256-geprüft, Lock, `xz -T<cpus>`, atomarer Swap nach `/tmp/blender`
- `/blender_render` (CPU Default / **GPU** bei OPTIX): Live-Log, erzwingt Settings nach User-exec, sammelt User-Frames ein; Galerie erst nach fertigem Frame. Exit 0 + 0 Frames = Fehler, ZIP kann nur Skript enthalten (für CPU-Vorschau 8–32 Samples/1 Frame).
- `/run_cpu` (CPU) · `/run_gpu` (**GPU**): Prozessgruppen-Timeout (SIGTERM→SIGKILL), Delta-Sync
- `/list_files`, `/fetch_file`, `/list_tree`, `/publish_file`, `/list_jobs`, `/sync_jobs`, `/cleanup_storage`, `/cleanup_public`, `/showcase_content` (CPU)
- Mailbox: `/propose_job`, `/get_proposal`, `/submit_signed_envelope` (Owner) · `/poll_signed_job`, `/report_job_result` (`AGENT_WORKER_TOKEN`)
- `/save_settings`, `/reload_settings`, `/export_backup`, `/import_backup` (CPU, Owner-only für private Werte)

## Bucket-Layout / Storage & Language
- **Öffentlich (weltlesbar):** `{PUBLIC_ROOT}/<key>` → Mount `/public_files` bzw. `{st.get('public_bucket_id') or '<AUTO_PUBLIC_BUCKET_OR_FALLBACK>'}` (Fallback `<privat>/public_showcase_files/`, Modus `{st.get('public_mode')}`):
  `manifest.json`, `index.html` (statische Demo-Seite), `steps/` (Tutorial + Beispiel-Szene), `gallery/` (Publish-Ziele), `public_index.json`.
- **Privat:** `home/owner/` · `home/users/<sub_hash>/` · `agent/` · `btmp/` · `logs/` · `modules/` (Checkpoints/LoRAs/Filter/`models.json`)
  · `bucket_rules/` (`index.json`, `owner_identity.json`, `retention.json`) · `dumps/` · `backups/<ts>/` · `docs/` · `tools/` (Blender-Cache) · `misc/`
- User: `{st['hf_user'] or '<INPUT_HF_USER>'}` · Privat-Bucket: `{st['bucket_id'] or '<INPUT_BUCKET_ID>'}` · Public-Bucket: `{st.get('public_bucket_id') or '<AUTO_PUBLIC_BUCKET_OR_FALLBACK>'}` · Dataset: `{st['dataset_repo'] or '<AUTO_DATASET_REPO_OR_DISABLED>'}`
- Modell-Cache: `/tmp/hf_home` (nur bewusst abgelegte eigene Checkpoints/LoRAs/Filter in `modules/`).
- UI-Sprache: `language` = `auto` (Accept-Language), `de` oder `en`.
"""


@guarded("owner", on_deny=lambda r, a: (None, _locked_msg(r, "en")))
def ui_export_backup(
    image_model: str = DEFAULT_CONFIG["image_model"],
    image_steps: int = DEFAULT_CONFIG["image_steps"],
    image_guidance: float = DEFAULT_CONFIG["image_guidance"],
    image_width: int = DEFAULT_CONFIG["image_width"],
    image_height: int = DEFAULT_CONFIG["image_height"],
    language: str = DEFAULT_CONFIG["language"],
    blender_samples: int = DEFAULT_CONFIG["blender_samples"],
    blender_device: str = DEFAULT_CONFIG["blender_device"],
    blender_resolution_pct: int = DEFAULT_CONFIG["blender_resolution_pct"],
    auto_upload_outputs: bool = DEFAULT_CONFIG["auto_upload_outputs"],
    bucket_prefix: str = DEFAULT_CONFIG["bucket_prefix"],
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
) -> tuple[str | None, str]:
    try:
        cfg = _apply_settings(
            image_model, image_steps, image_guidance, image_width, image_height, language,
            blender_samples, blender_device, blender_resolution_pct, auto_upload_outputs, bucket_prefix, push=True,
        )
        store.sync_jobs(actor=_actor)
        lang = resolve_language(cfg.get("language"), None)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        backup_path = local_root() / f"agent_backup_{stamp}.zip"
        manifest = {
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "version": 5, "layout": "linux-bucket-v2-showcase",
            "bucket_id": store.bucket_id, "dataset_repo": store.dataset_repo or None,
            "note": "Config, jobs, AGENTS.md. No tokens/secrets/private keys included.",
        }
        with zipfile.ZipFile(backup_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("config.json", json.dumps(cfg, indent=2, ensure_ascii=False))
            zf.writestr("jobs.json", json.dumps(store.load_jobs(_actor)[:200], indent=2, ensure_ascii=False))
            zf.writestr("AGENTS.md", build_agents_md())
            zf.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))
        store.upload_file(backup_path, f"backups/{stamp}/{backup_path.name}", actor=_actor)
        return str(backup_path), tr("export_ok", lang, name=backup_path.name)
    except Exception as exc:  # noqa: BLE001
        return None, f"[FEHLER / ERROR] {format_exc(exc)}"


@guarded("owner", on_deny=lambda r, a: (_locked_msg(r), *[gr.update() for _ in SETTING_KEYS]))
def ui_import_backup(
    uploaded: str | None,
    current_lang: str = DEFAULT_LANG,
    profile: gr.OAuthProfile | None = None,
    request: gr.Request | None = None,
    _actor: Actor = VISITOR_ACTOR,
):
    current_lang = _norm_lang(current_lang)
    src = uploaded.name if hasattr(uploaded, "name") else uploaded
    if not src:
        return (tr("import_none", current_lang), *[gr.update() for _ in SETTING_KEYS])
    try:
        if str(src).lower().endswith(".zip"):
            with zipfile.ZipFile(src) as zf:
                cfg_data = sanitize_config(json.loads(zf.read("config.json").decode("utf-8")))
                if "jobs.json" in zf.namelist():
                    jobs = json.loads(zf.read("jobs.json").decode("utf-8"))
                    if isinstance(jobs, list):
                        from storage import _write_durable

                        _write_durable(store.jobs_file, json.dumps(jobs[:200], indent=2, ensure_ascii=False).encode("utf-8"))
                        store._write_state_json("logs/jobs_owner.json", jobs[:200], mirror_name="jobs.json")
        else:
            cfg_data = sanitize_config(json.loads(Path(src).read_text("utf-8")))
        merged = {**STATE["cfg"], **cfg_data}
        STATE["cfg"] = store.save_config(merged, push=True)
        store.sync_jobs(actor=_actor)
        lang = resolve_language(STATE["cfg"].get("language"), None)
        return tr("import_ok", lang), *[gr.update(value=v) for v in _settings_values(_actor)]
    except Exception as exc:  # noqa: BLE001
        return (tr("import_fail", current_lang, err=format_exc(exc)), *[gr.update() for _ in SETTING_KEYS])


# ============================================================================
# Demo-Szene & Fail-Closed Gradio UI
# ============================================================================
DEMO_SCENE = '''import bpy, math

# Procedural trefoil knot – core bpy only (works under --factory-startup)
bpy.ops.object.select_all(action="SELECT")
bpy.ops.object.delete()

N = 240
verts, faces = [], []
R, r = 2.0, 0.42
sides = 16
for i in range(N):
    t = 2 * math.pi * i / N
    cx = (R + math.cos(3 * t)) * math.cos(2 * t)
    cy = (R + math.cos(3 * t)) * math.sin(2 * t)
    cz = math.sin(3 * t)
    for j in range(sides):
        a = 2 * math.pi * j / sides
        verts.append((cx + r * math.cos(a) * math.cos(2 * t), cy + r * math.cos(a) * math.sin(2 * t), cz + r * math.sin(a)))
for i in range(N):
    for j in range(sides):
        a = i * sides + j
        b = ((i + 1) % N) * sides + j
        c = ((i + 1) % N) * sides + (j + 1) % sides
        d = i * sides + (j + 1) % sides
        faces.append((a, b, c, d))

mesh = bpy.data.meshes.new("Trefoil")
mesh.from_pydata(verts, [], faces)
mesh.update()
obj = bpy.data.objects.new("Trefoil", mesh)
bpy.context.collection.objects.link(obj)
for poly in mesh.polygons:
    poly.use_smooth = True

mat = bpy.data.materials.new("Metal")
mat.use_nodes = True
bsdf = mat.node_tree.nodes.get("Principled BSDF")
bsdf.inputs["Base Color"].default_value = (0.18, 0.45, 0.95, 1.0)
bsdf.inputs["Metallic"].default_value = 0.85
bsdf.inputs["Roughness"].default_value = 0.22
obj.data.materials.append(mat)

bpy.ops.mesh.primitive_plane_add(size=30, location=(0, 0, -1.4))
floor_mat = bpy.data.materials.new("Floor")
floor_mat.use_nodes = True
floor_mat.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (0.04, 0.045, 0.06, 1.0)
bpy.context.active_object.data.materials.append(floor_mat)

bpy.ops.object.camera_add(location=(5.5, -5.5, 3.8))
cam = bpy.context.active_object
cam.rotation_euler = (-cam.location).to_track_quat("-Z", "Y").to_euler()
bpy.context.scene.camera = cam

for loc, energy, size in [((4, -2, 6), 1100, 4.0), ((-3, -1, 3), 600, 3.0), ((0, 4, 4), 800, 3.0)]:
    bpy.ops.object.light_add(type="AREA", location=loc)
    light = bpy.context.active_object
    light.data.energy = energy
    light.data.size = size
    light.rotation_euler = (-light.location).to_track_quat("-Z", "Y").to_euler()

bpy.context.scene.world.color = (0.02, 0.02, 0.03)
bpy.context.scene.render.resolution_x = 800
bpy.context.scene.render.resolution_y = 800
'''

cfg_boot = PUBLIC_BOOT_CFG
boot_lang = DEFAULT_LANG


def _brand_html(lang: str) -> str:
    return (
        '<div style="line-height:1.1;min-width:150px;display:flex;align-items:baseline;gap:8px;flex-wrap:wrap">'
        f'<span style="font-weight:800;font-size:16px;letter-spacing:-0.01em">{tr("brand_title", lang)}</span>'
        f'<span class="tm-muted" style="font-size:10.5px">{tr("brand_sub", lang)}</span></div>'
    )


with gr.Blocks(title="Agent Workstation") as demo:
    gr.HTML(f"<style>{TASKMGR_CSS}</style>", container=False, padding=False)
    gr.HTML("<style>#blend-code .cm-editor{resize:vertical;overflow:auto;min-height:120px}#blend-code .cm-scroller{overflow:auto}</style>", container=False, padding=False)

    # Optional owner monitor; no initial private data and no write controls.
    with gr.Accordion("Owner monitor / Owner-Übersicht", open=False):
        hub_monitor_btn = gr.Button("Refresh owner status / Owner-Status aktualisieren")
        hub_monitor_result = gr.JSON(value={})
        hub_monitor_btn.click(ui_hub_owner_monitor, inputs=None,
                              outputs=hub_monitor_result, api_name="hub_owner_monitor")

    # ---------------- Schmaler Sticky Header (1 Zeile, fail-closed) ----------------
    with gr.Column(elem_id="app-header"):
        with gr.Row(equal_height=True, elem_id="app-topbar"):
            brand_html = bind_fn(
                gr.HTML(_brand_html(boot_lang), scale=3, min_width=160, container=False, padding=False),
                lambda lang: {"value": _brand_html(lang)},
            )
            header_live = gr.HTML(render_header(boot_lang, False, VISITOR_ACTOR), scale=4, min_width=200, container=False, padding=False)
            login_btn = gr.LoginButton(size="sm", scale=1, min_width=120)
            lang_radio = bind_fn(
                gr.Radio(choices=[("DE", "de"), ("EN", "en")], value=boot_lang, show_label=False, container=False, scale=1, min_width=105, elem_id="lang-switch"),
                lambda lang: {"value": lang},
            )
            health_btn = bind(gr.Button(tr("refresh_health", boot_lang), size="sm", scale=1, min_width=90), "refresh_health", "value")
        verify_banner = gr.Markdown("")

        with bind(gr.Accordion(tr("tm_accordion_label", boot_lang), open=False, elem_id="tm-accordion"), "tm_accordion_label"):
            with gr.Row():
                gpu_unlock = bind(
                    gr.Checkbox(value=False, label=tr("gpu_unlock_label", boot_lang), interactive=True, scale=2, min_width=190),
                    "gpu_unlock_label",
                )
                tm_auto = bind(gr.Checkbox(value=True, label=tr("tm_autorefresh", boot_lang), scale=1), "tm_autorefresh")
                tm_interval = bind(gr.Slider(1, 60, value=3, step=1, label=tr("tm_interval_label", boot_lang), scale=1), "tm_interval_label")
            with gr.Row():
                tm_cat = bind_fn(
                    gr.Dropdown(
                        choices=[(tr("cat_all", boot_lang), "all"), (tr("cat_ai", boot_lang), "ai"), (tr("cat_tools", boot_lang), "tools"), (tr("cat_app", boot_lang), "app"), (tr("cat_system", boot_lang), "system")],
                        value="all", label=tr("tm_category_label", boot_lang), scale=1,
                    ),
                    lambda lang: {
                        "label": tr("tm_category_label", lang),
                        "choices": [(tr("cat_all", lang), "all"), (tr("cat_ai", lang), "ai"), (tr("cat_tools", lang), "tools"), (tr("cat_app", lang), "app"), (tr("cat_system", lang), "system")],
                    },
                )
                tm_only = bind(gr.Checkbox(value=False, label=tr("tm_only_workloads", boot_lang), scale=1), "tm_only_workloads")
                tm_sort = bind(gr.Dropdown(choices=SORT_CHOICES, value="category", label=tr("tm_sort_label", boot_lang), scale=1), "tm_sort_label")
                tm_limit = gr.Slider(5, 100, value=40, step=5, label="Max. Prozesse / Max rows", scale=1)
                tm_refresh_btn = bind(gr.Button(tr("tm_refresh_procs", boot_lang), size="sm", scale=1), "tm_refresh_procs", "value")
                tm_snap_btn = gr.Button("Snapshot JSON", size="sm", scale=1)
            tm_timer = gr.Timer(3.0, active=True)
            tm_hw_html = gr.HTML(hardware_html(boot_lang, None, [], {}, VISITOR_ACTOR))
            tm_instances_html = gr.HTML("")

            with gr.Row():
                with gr.Column(scale=3):
                    bind(gr.Markdown(f"#### {tr('my_jobs_title', boot_lang)}"), "my_jobs_title", "value")
                    my_jobs_table = gr.Dataframe(headers=JOB_COLS, value=[], interactive=False)
                    with gr.Row():
                        attach_job_id = gr.Textbox(value="", label="Job-ID (Attach)", scale=2)
                        attach_btn = bind(gr.Button(tr("attach_btn", boot_lang), size="sm", scale=1), "attach_btn", "value")
                        stop_confirm = gr.Checkbox(value=False, label="Confirm stop", scale=1)
                        stop_btn = bind(gr.Button(tr("stop_job_btn", boot_lang), size="sm", variant="stop", scale=1), "stop_job_btn", "value")
                with gr.Column(scale=2):
                    attach_log = bind(gr.Textbox(value="", label=tr("attach_log_label", boot_lang), lines=6, autoscroll=True), "attach_log_label")
                    attach_msg = gr.Textbox(value="", show_label=False, interactive=False)

            bind(gr.Markdown(tr("tm_pick_row_hint", boot_lang)), "tm_pick_row_hint", "value")
            proc_table = bind_fn(
                gr.Dataframe(headers=[tr(k, boot_lang) for k in PROC_HEADER_KEYS], value=[], interactive=False, wrap=False),
                lambda lang: {"headers": [tr(k, lang) for k in PROC_HEADER_KEYS]},
            )
            with gr.Group(visible=False) as kill_group:
                bind(gr.Markdown(f"#### {tr('tm_kill_title', boot_lang)}"), "tm_kill_title", "value")
                with gr.Row():
                    kill_pid = bind(gr.Number(value=0, precision=0, label=tr("tm_pid_label", boot_lang)), "tm_pid_label")
                    kill_sig = bind(gr.Radio(choices=["SIGTERM", "SIGKILL"], value="SIGTERM", label=tr("tm_signal_label", boot_lang)), "tm_signal_label")
                    kill_confirm = bind(gr.Checkbox(value=False, label=tr("tm_kill_confirm", boot_lang)), "tm_kill_confirm")
                    kill_btn = bind(gr.Button(tr("tm_kill_btn", boot_lang), variant="stop"), "tm_kill_btn", "value")
                kill_msg = bind(gr.Textbox(value="", label=tr("status_label", boot_lang), interactive=False), "status_label")

    # ---------------- Haupt-Tabs (Owner-Tools starten versteckt bis Verify!) ----------------
    with gr.Tabs() as main_tabs:
        with gr.Tab(tr("tab_blender", boot_lang), id="blender") as tab_blender:
            bind(tab_blender, "tab_blender")
            with gr.Row():
                with gr.Column(scale=3):
                    with gr.Accordion(tr("blend_code_label", boot_lang), open=True, elem_id="blend-code-acc") as blend_acc:
                        bind(blend_acc, "blend_code_label")
                        blend_code = bind(gr.Code(value=DEMO_SCENE, language="python", label=tr("blend_code_label", boot_lang), lines=16, max_lines=16, elem_id="blend-code"), "blend_code_label")
                    blend_assets = bind(gr.File(label=tr("blend_assets_label", boot_lang), visible=False), "blend_assets_label")
                    with gr.Row():
                        blend_samples = bind(gr.Slider(1, 2048, step=1, value=cfg_boot["blender_samples"], label=tr("samples_label", boot_lang)), "samples_label")
                        blend_device = bind_fn(
                            gr.Dropdown(["CPU", "OPTIX", "CUDA"], value="CPU", label=tr("device_label", boot_lang, cpus=CPUS)),
                            lambda lang: {"label": tr("device_label", lang, cpus=CPUS)},
                        )
                        blend_res = bind(gr.Slider(10, 200, step=10, value=cfg_boot["blender_resolution_pct"], label=tr("res_label", boot_lang)), "res_label")
                    with gr.Row():
                        blend_f0 = bind(gr.Number(value=1, precision=0, label=tr("frame_start_label", boot_lang)), "frame_start_label")
                        blend_f1 = bind(gr.Number(value=1, precision=0, label=tr("frame_end_label", boot_lang)), "frame_end_label")
                    blend_confirm = bind(gr.Checkbox(value=False, label=tr("confirm_gpu_label", boot_lang)), "confirm_gpu_label")
                    blend_metrics_opt = bind(gr.Checkbox(value=False, label=tr("job_metrics_toggle", boot_lang), visible=False), "job_metrics_toggle")
                    with gr.Row():
                        blend_btn = bind(gr.Button(tr("render_btn", boot_lang), variant="primary"), "render_btn", "value")
                        blend_install_btn = bind(gr.Button(tr("install_blender_btn", boot_lang), visible=False), "install_blender_btn", "value")
                    # Kein Frame vor Abschluss: bei hohen Samples minutenlang nur Live-Log, keine Galerie.
                    bind(gr.Markdown(tr("render_frames_hint", boot_lang)), "render_frames_hint", "value")
                with gr.Column(scale=2):
                    blend_gallery = bind(gr.Gallery(label=tr("frames_label", boot_lang), columns=2, height=340), "frames_label")
                    blend_zip = bind(gr.File(label=tr("blend_zip_label", boot_lang)), "blend_zip_label")
                    blend_log = bind(gr.Textbox(value="", label=tr("render_log_label", boot_lang), lines=10, autoscroll=True), "render_log_label")
            with gr.Row():
                with bind(gr.Accordion(tr("job_trace_title", boot_lang), open=False), "job_trace_title"):
                    blend_trace = gr.HTML("")
                with gr.Accordion(tr("job_metrics_title", boot_lang), open=False, visible=False) as blend_metrics_acc:
                    bind(blend_metrics_acc, "job_metrics_title")
                    blend_metrics = gr.JSON(value={})
            blend_btn.click(
                ui_blender_render,
                inputs=[blend_code, blend_assets, blend_samples, blend_device, blend_res, blend_f0, blend_f1, gpu_unlock, blend_confirm, lang_radio, blend_metrics_opt],
                outputs=[blend_gallery, blend_zip, blend_log, blend_trace, blend_metrics],
                api_name="blender_render", concurrency_limit=2,
            )
            blend_install_btn.click(ui_install_blender, inputs=[lang_radio], outputs=[blend_log], api_name="install_blender")

        # ---------------- Owner: Bild-/Video-Studio ----------------
        with gr.Tab(tr("tab_image", boot_lang), id="image", visible=False) as tab_image:
            bind(tab_image, "tab_image")
            with gr.Row():
                with gr.Column(scale=1):
                    img_prompt = bind_fn(
                        gr.Textbox(value="", label=tr("prompt_label", boot_lang), lines=3, placeholder=tr("prompt_placeholder", boot_lang)),
                        lambda lang: {"label": tr("prompt_label", lang), "placeholder": tr("prompt_placeholder", lang)},
                    )
                    img_model = bind(
                        gr.Dropdown(choices=list(DEFAULT_SUGGESTIONS), value=cfg_boot["image_model"], allow_custom_value=True, label=tr("model_label", boot_lang)),
                        "model_label",
                    )
                    img_neg = bind(gr.Textbox(value="", label=tr("neg_prompt_label", boot_lang), lines=2), "neg_prompt_label")
                    with gr.Row():
                        img_w = bind(gr.Slider(256, 2048, step=64, value=cfg_boot["image_width"], label=tr("width_label", boot_lang)), "width_label")
                        img_h = bind(gr.Slider(256, 2048, step=64, value=cfg_boot["image_height"], label=tr("height_label", boot_lang)), "height_label")
                    with gr.Row():
                        img_steps = bind(gr.Slider(1, 50, step=1, value=cfg_boot["image_steps"], label=tr("steps_label", boot_lang)), "steps_label")
                        img_guid = bind(gr.Slider(0.0, 15.0, step=0.5, value=cfg_boot["image_guidance"], label=tr("guidance_label", boot_lang)), "guidance_label")
                    with gr.Row():
                        img_seed = bind(gr.Number(value=-1, precision=0, label=tr("seed_label", boot_lang)), "seed_label")
                        img_frames = gr.Slider(1, 81, step=4, value=17, label="Video-Frames (Wan/Video)")
                    img_confirm = bind(gr.Checkbox(value=False, label=tr("confirm_gpu_label", boot_lang)), "confirm_gpu_label")
                    with bind(gr.Accordion(tr("advanced_label", boot_lang), open=False), "advanced_label"):
                        img_loras = bind_fn(
                            gr.Textbox(value="", label=tr("loras_json_label", boot_lang), lines=2, placeholder=tr("loras_placeholder", boot_lang)),
                            lambda lang: {"label": tr("loras_json_label", lang), "placeholder": tr("loras_placeholder", lang)},
                        )
                        with gr.Row():
                            img_family = gr.Dropdown(choices=[("Auto (model_index.json)", ""), ("FLUX", "flux"), ("SDXL", "sdxl"), ("SD1.5", "sd15"), ("Qwen-Image", "qwen"), ("Wan/Video", "wan")], value="", label="Family Override")
                            img_filter = bind(gr.Textbox(value="default", label=tr("filter_label", boot_lang)), "filter_label")
                        inspect_btn = gr.Button("Inspect Model (RAM / Klasse)", size="sm")
                        inspect_out = gr.JSON(value={})
                    with gr.Row():
                        preload_btn = bind(gr.Button(tr("preload_btn", boot_lang)), "preload_btn", "value")
                        unload_btn = bind(gr.Button(tr("unload_btn", boot_lang)), "unload_btn", "value")
                    img_btn = bind(gr.Button(tr("generate_btn", boot_lang), variant="primary"), "generate_btn", "value")
                with gr.Column(scale=1):
                    img_out = bind(gr.Image(type="filepath", label=tr("result_image_label", boot_lang)), "result_image_label")
                    img_file = bind(gr.File(label=tr("png_download_label", boot_lang)), "png_download_label")
                    img_log = bind(gr.Code(label=tr("meta_label", boot_lang), language="json"), "meta_label")
                    img_trace = gr.HTML("")
                    preload_msg = gr.Textbox(value="", show_label=False, interactive=False)

            inspect_btn.click(ui_inspect_model, inputs=[img_model, img_family], outputs=[inspect_out], api_name="inspect_model")
            preload_btn.click(ui_preload_model, inputs=[img_model, lang_radio, img_loras, img_family], outputs=[preload_msg], api_name="preload_model")
            unload_btn.click(ui_unload_models, inputs=[lang_radio], outputs=[preload_msg, header_live, tm_hw_html], api_name="unload_models")
            img_btn.click(
                ui_generate_image,
                inputs=[img_prompt, img_model, img_neg, img_w, img_h, img_steps, img_guid, img_seed, gpu_unlock, img_confirm, lang_radio, img_loras, img_filter, img_family, img_frames],
                outputs=[img_out, img_file, img_log, img_trace],
                api_name="generate_image", concurrency_limit=1,
            )

        # ---------------- Owner: Task-Runner ----------------
        with gr.Tab(tr("tab_runner", boot_lang), id="runner", visible=False) as tab_runner:
            bind(tab_runner, "tab_runner")
            bind_fn(gr.Markdown(tr("runner_info", boot_lang, cpus=CPUS)), lambda lang: {"value": tr("runner_info", lang, cpus=CPUS)})
            run_cmd = bind(
                gr.Code(value='echo "Effective CPUs: $AGENT_EFFECTIVE_CPUS · OMP=$OMP_NUM_THREADS · Actor=$AGENT_ACTOR_ID"', language="shell", label=tr("cmd_label", boot_lang), lines=4),
                "cmd_label",
            )
            with gr.Row():
                run_zip = bind(gr.File(label=tr("input_zip_label", boot_lang)), "input_zip_label")
                run_sync = bind_fn(
                    gr.Textbox(value="", label=tr("sync_label", boot_lang), placeholder=tr("sync_placeholder", boot_lang)),
                    lambda lang: {"label": tr("sync_label", lang), "placeholder": tr("sync_placeholder", lang)},
                )
                run_timeout = bind(gr.Slider(10, 600, step=10, value=120, label=tr("timeout_label", boot_lang)), "timeout_label")
            run_confirm = bind(gr.Checkbox(value=False, label=tr("confirm_gpu_label", boot_lang)), "confirm_gpu_label")
            run_metrics_opt = bind(gr.Checkbox(value=False, label=tr("job_metrics_toggle", boot_lang)), "job_metrics_toggle")
            with gr.Row():
                run_cpu_btn = bind(gr.Button(tr("run_cpu_btn", boot_lang), variant="secondary"), "run_cpu_btn", "value")
                run_gpu_btn = bind(gr.Button(tr("run_gpu_btn", boot_lang), variant="primary"), "run_gpu_btn", "value")
            run_out_zip = bind(gr.File(label=tr("run_out_label", boot_lang)), "run_out_zip" if False else "run_out_label")
            run_log = bind(gr.Textbox(value="", label=tr("run_log_label", boot_lang), lines=10, autoscroll=True), "run_log_label")
            with gr.Row():
                with bind(gr.Accordion(tr("job_trace_title", boot_lang), open=False), "job_trace_title"):
                    run_trace = gr.HTML("")
                with bind(gr.Accordion(tr("job_metrics_title", boot_lang), open=False), "job_metrics_title"):
                    run_metrics = gr.JSON(value={})
            run_cpu_btn.click(
                ui_run_cpu, inputs=[run_cmd, run_zip, run_timeout, run_sync, lang_radio, run_metrics_opt],
                outputs=[run_out_zip, run_log, run_trace, run_metrics], api_name="run_cpu",
            )
            run_gpu_btn.click(
                ui_run_gpu, inputs=[run_cmd, run_zip, run_timeout, run_sync, gpu_unlock, run_confirm, lang_radio, run_metrics_opt],
                outputs=[run_out_zip, run_log, run_trace, run_metrics], api_name="run_gpu", concurrency_limit=1,
            )

        # ---------------- Dateien, Baum, Vorschau & Verlauf (rollengefiltert) ----------------
        with gr.Tab(tr("tab_files", boot_lang), id="files") as tab_files:
            bind(tab_files, "tab_files")
            bind(gr.Markdown(f"#### {tr('tree_title', boot_lang)}"), "tree_title", "value")
            with gr.Row():
                tree_prefix = gr.Textbox(value="", label="Prefix (leer = Root / empty = root)", scale=3)
                tree_depth = gr.Slider(1, 4, value=2, step=1, label="Tiefe / Depth", scale=1)
                tree_refresh = bind(gr.Button(tr("tree_refresh_btn", boot_lang), scale=1), "tree_refresh_btn", "value")
            tree_json = gr.JSON(value=[])
            tree_refresh.click(ui_list_tree, inputs=[tree_prefix, tree_depth], outputs=[tree_json], api_name="list_tree")

            with gr.Row():
                with gr.Column(scale=1):
                    with gr.Row():
                        files_prefix = gr.Textbox(value="", label=tr("prefix_label", boot_lang))
                        bind(files_prefix, "prefix_label")
                        files_refresh = bind(gr.Button(tr("list_files_btn", boot_lang)), "list_files_btn", "value")
                    files_table = bind_fn(
                        gr.Dataframe(headers=[tr("col_path", boot_lang), tr("col_size", boot_lang), tr("col_source", boot_lang)], interactive=False, label=tr("files_table_label", boot_lang)),
                        lambda lang: {"label": tr("files_table_label", lang), "headers": [tr("col_path", lang), tr("col_size", lang), tr("col_source", lang)]},
                    )
                    files_refresh.click(ui_list_files, inputs=[files_prefix, lang_radio], outputs=[files_table], api_name="list_files")
                    with gr.Row():
                        fetch_path = bind(gr.Textbox(value="", label=tr("fetch_path_label", boot_lang)), "fetch_path_label")
                        fetch_btn = bind(gr.Button(tr("fetch_btn", boot_lang)), "fetch_btn", "value")
                    with gr.Row(visible=False) as publish_row:
                        pub_btn = bind(gr.Button(tr("publish_btn", boot_lang), size="sm"), "publish_btn", "value")
                        unpub_btn = bind(gr.Button(tr("unpublish_btn", boot_lang), size="sm", variant="stop"), "unpublish_btn", "value")
                    fetch_out = bind(gr.File(label=tr("fetched_file_label", boot_lang)), "fetched_file_label")
                    fetch_msg = bind(gr.Textbox(value="", label=tr("status_label", boot_lang)), "status_label")
                with gr.Column(scale=1):
                    bind(gr.Markdown(f"#### {tr('preview_title', boot_lang)}"), "preview_title", "value")
                    prev_img = bind(gr.Image(type="filepath", visible=False, label=tr("preview_image_label", boot_lang), height=300), "preview_image_label")
                    prev_3d = bind(gr.Model3D(visible=False, label=tr("preview_3d_label", boot_lang), height=300), "preview_3d_label")
                    prev_meta = gr.Markdown("")

            fetch_btn.click(ui_fetch_file, inputs=[fetch_path, lang_radio], outputs=[fetch_out, fetch_msg], api_name="fetch_file")
            fetch_btn.click(ui_preview_path, inputs=[fetch_path, lang_radio], outputs=[prev_img, prev_3d, fetch_out, prev_meta], api_name=False)

            @guarded("public")
            def _on_file_row(
                evt: gr.SelectData,
                lang: str,
                profile: gr.OAuthProfile | None = None,
                request: gr.Request | None = None,
                _actor: Actor = VISITOR_ACTOR,
            ):
                # Direkt den Zeilenwert dieses Events nutzen (kein globaler Index -> keine Cross-Session-Race!).
                # Die Pfad-Allowlist in ui_preview_path/check_actor_path schützt serverseitig.
                rv = getattr(evt, "row_value", None)
                val = str(rv[0]) if isinstance(rv, (list, tuple)) and rv else (str(evt.value) if isinstance(evt.value, str) else "")
                img_u, m3d_u, file_u, meta_txt = ui_preview_path(val, lang, profile=profile, request=request)
                return val, img_u, m3d_u, file_u, meta_txt

            files_table.select(_on_file_row, inputs=[lang_radio], outputs=[fetch_path, prev_img, prev_3d, fetch_out, prev_meta], api_name=False)

            @guarded("owner", on_deny=lambda r, a: _locked_msg(r))
            def _pub_ui(p: str, profile: gr.OAuthProfile | None = None, request: gr.Request | None = None, _actor: Actor = VISITOR_ACTOR) -> str:
                return ui_publish_file(p, True, profile=profile, request=request)

            @guarded("owner", on_deny=lambda r, a: _locked_msg(r))
            def _unpub_ui(p: str, profile: gr.OAuthProfile | None = None, request: gr.Request | None = None, _actor: Actor = VISITOR_ACTOR) -> str:
                return ui_publish_file(p, False, profile=profile, request=request)

            pub_btn.click(_pub_ui, inputs=[fetch_path], outputs=[fetch_msg], api_name=False)
            unpub_btn.click(_unpub_ui, inputs=[fetch_path], outputs=[fetch_msg], api_name=False)
            pub_make_flag = gr.Checkbox(value=True, visible=False)
            pub_api_btn = gr.Button(visible=False)
            pub_api_btn.click(ui_publish_file, inputs=[fetch_path, pub_make_flag], outputs=[fetch_msg], api_name="publish_file")

            bind(gr.Markdown(tr("recent_jobs_md", boot_lang)), "recent_jobs_md", "value")
            with gr.Row():
                jobs_btn = bind(gr.Button(tr("jobs_refresh_btn", boot_lang)), "jobs_refresh_btn", "value")
                jobs_sync_btn = bind(gr.Button(tr("jobs_sync_btn", boot_lang)), "jobs_sync_btn", "value")
            jobs_table = bind_fn(
                gr.Dataframe(headers=[tr("col_time", boot_lang), tr("col_kind", boot_lang), tr("col_status", boot_lang), tr("col_details", boot_lang)], interactive=False),
                lambda lang: {"headers": [tr("col_time", lang), tr("col_kind", lang), tr("col_status", lang), tr("col_details", lang)]},
            )
            jobs_btn.click(ui_job_rows, inputs=None, outputs=[jobs_table], api_name="list_jobs")
            jobs_sync_btn.click(ui_sync_jobs, inputs=None, outputs=[jobs_table], api_name="sync_jobs")

            with gr.Accordion(tr("cleanup_title", boot_lang), open=False, visible=False) as cleanup_acc:
                bind(cleanup_acc, "cleanup_title")
                with gr.Row():
                    cl_keep = bind(gr.Slider(1, 200, step=1, value=30, label=tr("cleanup_keep_label", boot_lang)), "cleanup_keep_label")
                    cl_age = bind(gr.Number(value=24.0, label=tr("cleanup_age_label", boot_lang)), "cleanup_age_label")
                    cl_bucket = bind(gr.Checkbox(value=True, label=tr("cleanup_bucket_label", boot_lang)), "cleanup_bucket_label")
                    cl_confirm = bind(gr.Checkbox(value=False, label=tr("cleanup_confirm_label", boot_lang)), "cleanup_confirm_label")
                with gr.Row():
                    cl_dry = bind(gr.Button(tr("cleanup_dry_btn", boot_lang)), "cleanup_dry_btn", "value")
                    cl_run = bind(gr.Button(tr("cleanup_run_btn", boot_lang), variant="stop"), "cleanup_run_btn", "value")
                cl_json = gr.JSON(value={})

                @guarded("owner", on_deny=lambda r, a: {"error": _locked_msg(r)})
                def _cl_dry(k: float, a: float, b: bool, profile: gr.OAuthProfile | None = None, request: gr.Request | None = None, _actor: Actor = VISITOR_ACTOR) -> dict[str, Any]:
                    return ui_cleanup_storage(k, a, b, False, profile=profile, request=request)

                cl_dry.click(_cl_dry, inputs=[cl_keep, cl_age, cl_bucket], outputs=[cl_json], api_name=False)
                cl_run.click(ui_cleanup_storage, inputs=[cl_keep, cl_age, cl_bucket, cl_confirm], outputs=[cl_json], api_name="cleanup_storage")
                bind(gr.Markdown(tr("cleanup_public_hint", boot_lang)), "cleanup_public_hint")
                with gr.Row():
                    cl_pub_prefix = bind(gr.Textbox(value="gallery/", label=tr("cleanup_public_label", boot_lang)), "cleanup_public_label")
                    cl_pub_age = bind(gr.Number(value=0.0, minimum=0.0, label=tr("cleanup_public_age_label", boot_lang)), "cleanup_public_age_label")
                    cl_pub_confirm = bind(gr.Checkbox(value=False, label=tr("cleanup_public_confirm_label", boot_lang)), "cleanup_public_confirm_label")
                with gr.Row():
                    cl_pub_dry = bind(gr.Button(tr("cleanup_dry_btn", boot_lang)), "cleanup_dry_btn", "value")
                    cl_pub_run = bind(gr.Button(tr("cleanup_public_run_btn", boot_lang), variant="stop"), "cleanup_public_run_btn", "value")
                cl_pub_json = gr.JSON(value={})

                @guarded("owner", on_deny=lambda r, a: {"error": _locked_msg(r)})
                def _cl_pub_dry(p: str, h: float, profile: gr.OAuthProfile | None = None, request: gr.Request | None = None, _actor: Actor = VISITOR_ACTOR) -> dict[str, Any]:
                    return ui_cleanup_public(p, h, False, profile=profile, request=request)

                cl_pub_dry.click(_cl_pub_dry, inputs=[cl_pub_prefix, cl_pub_age], outputs=[cl_pub_json], api_name=False)
                cl_pub_run.click(ui_cleanup_public, inputs=[cl_pub_prefix, cl_pub_age, cl_pub_confirm], outputs=[cl_pub_json], api_name="cleanup_public")

        # ---------------- Owner: Einstellungen & Backup ----------------
        with gr.Tab(tr("tab_settings", boot_lang), id="settings", visible=False) as tab_settings:
            bind(tab_settings, "tab_settings")
            settings_info_md = gr.Markdown("")
            with gr.Row():
                set_model = bind(gr.Dropdown(choices=list(DEFAULT_SUGGESTIONS), value=cfg_boot["image_model"], allow_custom_value=True, label=tr("set_model_label", boot_lang)), "set_model_label")
                set_steps = bind(gr.Slider(1, 50, step=1, value=cfg_boot["image_steps"], label=tr("set_steps_label", boot_lang)), "set_steps_label")
                set_guid = bind(gr.Slider(0.0, 15.0, step=0.5, value=cfg_boot["image_guidance"], label=tr("set_guid_label", boot_lang)), "set_guid_label")
            with gr.Row():
                set_w = bind(gr.Slider(256, 2048, step=64, value=cfg_boot["image_width"], label=tr("set_w_label", boot_lang)), "set_w_label")
                set_h = bind(gr.Slider(256, 2048, step=64, value=cfg_boot["image_height"], label=tr("set_h_label", boot_lang)), "set_h_label")
                set_lang = bind(gr.Dropdown(choices=LANG_PREF_CHOICES, value="auto", label=tr("set_lang_label", boot_lang)), "set_lang_label")
            with gr.Row():
                set_b_samples = bind(gr.Slider(1, 2048, step=1, value=cfg_boot["blender_samples"], label=tr("set_b_samples_label", boot_lang)), "set_b_samples_label")
                set_b_dev = bind(gr.Dropdown(["CPU", "OPTIX", "CUDA"], value="CPU", label=tr("set_b_dev_label", boot_lang)), "set_b_dev_label")
                set_b_res = bind(gr.Slider(10, 200, step=10, value=cfg_boot["blender_resolution_pct"], label=tr("set_b_res_label", boot_lang)), "set_b_res_label")
            with gr.Row():
                set_auto = bind(gr.Checkbox(value=cfg_boot["auto_upload_outputs"], label=tr("set_auto_label", boot_lang)), "set_auto_label")
                set_prefix = bind(gr.Textbox(value=cfg_boot["bucket_prefix"], label=tr("set_prefix_label", boot_lang)), "set_prefix_label")

            setting_inputs = [set_model, set_steps, set_guid, set_w, set_h, set_lang, set_b_samples, set_b_dev, set_b_res, set_auto, set_prefix]
            with gr.Row():
                save_btn = bind(gr.Button(tr("save_btn", boot_lang), variant="primary"), "save_btn", "value")
                reload_btn = bind(gr.Button(tr("reload_btn", boot_lang)), "reload_btn", "value")
            settings_msg = bind(gr.Textbox(value="", label=tr("status_label", boot_lang), lines=2), "status_label")

            bind(gr.Markdown(tr("backup_md", boot_lang)), "backup_md", "value")
            with gr.Row():
                export_btn = bind(gr.Button(tr("export_btn", boot_lang)), "export_btn", "value")
                export_file = bind(gr.File(label=tr("export_file_label", boot_lang)), "export_file_label")
            export_msg = bind(gr.Textbox(value="", label=tr("export_status_label", boot_lang)), "export_status_label")
            with gr.Row():
                import_file = bind(gr.File(label=tr("import_label", boot_lang), file_types=[".zip", ".json"]), "import_label")
                import_btn = bind(gr.Button(tr("import_btn", boot_lang), variant="stop"), "import_btn", "value")

            with gr.Accordion(tr("mailbox_title", boot_lang), open=False) as mb_acc:
                bind(mb_acc, "mailbox_title")
                with gr.Row():
                    mb_list_btn = gr.Button("Proposals listen / List", size="sm")
                    mb_out = gr.JSON(value={})

                @guarded("owner", on_deny=lambda r, a: {"ok": False, "error": _locked_msg(r)})
                def _mb_list(profile: gr.OAuthProfile | None = None, request: gr.Request | None = None, _actor: Actor = VISITOR_ACTOR) -> dict[str, Any]:
                    return list_proposals(_actor)

                mb_list_btn.click(_mb_list, outputs=[mb_out], api_name=False)

        # ---------------- Variabler Showcase-Tab ganz rechts ----------------
        with gr.Tab("Showcase & Tutorial", id="showcase", visible=get_config().showcase_active) as tab_showcase:
            showcase_status_md = gr.Markdown("")
            sc_step_state = gr.Number(value=0, visible=False)
            with gr.Row():
                sc_prev = gr.Button("← Zurück / Back", size="sm", scale=1)
                sc_step_title = gr.Markdown("### …", scale=3)
                sc_next = gr.Button("Weiter / Next →", size="sm", variant="primary", scale=1)
            sc_md = gr.Markdown("")
            sc_load_scene_btn = bind(gr.Button(tr("load_scene_btn", boot_lang), visible=False), "load_scene_btn", "value")
            sc_json = gr.JSON(value={}, visible=False)

    # ---------------- Health Debug (AUSSERHALB gr.Tabs: Gradio 6.33 erlaubt dort nur gr.Tab-Kinder!) ----------------
    with gr.Accordion(tr("health_debug", boot_lang), open=False, visible=False) as raw_acc:
        bind(raw_acc, "health_debug")
        health_json = gr.JSON(value=health_payload(boot_lang, False, VISITOR_ACTOR))

    # ---------------- Unsichtbare Mailbox-API-Endpunkte ----------------
    mb_prop_in = gr.Textbox(value="", visible=False)
    mb_pid_in = gr.Textbox(value="", visible=False)
    mb_env_in = gr.Textbox(value="", visible=False)
    mb_out_api = gr.JSON(value={}, visible=False)
    mb_worker_in = gr.Textbox(value="", visible=False)
    mb_wait_in = gr.Number(value=10.0, visible=False)
    mb_status_in = gr.Textbox(value="", visible=False)
    mb_hash_in = gr.Textbox(value="", visible=False)
    mb_receipt_in = gr.Textbox(value="", visible=False)
    b_prop = gr.Button(visible=False)
    b_prop.click(ui_propose_job, inputs=[mb_prop_in], outputs=[mb_out_api], api_name="propose_job")
    b_getp = gr.Button(visible=False)
    b_getp.click(ui_get_proposal, inputs=[mb_pid_in], outputs=[mb_out_api], api_name="get_proposal")
    b_sub = gr.Button(visible=False)
    b_sub.click(ui_submit_signed_envelope, inputs=[mb_pid_in, mb_env_in], outputs=[mb_out_api], api_name="submit_signed_envelope")
    b_poll = gr.Button(visible=False)
    b_poll.click(ui_poll_signed_job, inputs=[mb_worker_in, mb_wait_in], outputs=[mb_out_api], api_name="poll_signed_job")
    b_rep = gr.Button(visible=False)
    b_rep.click(ui_report_job_result, inputs=[mb_pid_in, mb_status_in, mb_hash_in, mb_receipt_in], outputs=[mb_out_api], api_name="report_job_result")

    # ---------------- Task-Manager Events (alle @guarded!) ----------------
    @guarded("public")
    def on_proc_select(evt: gr.SelectData, profile: gr.OAuthProfile | None = None, request: gr.Request | None = None, _actor: Actor = VISITOR_ACTOR) -> Any:
        if not (_actor.is_owner or _actor.is_hf_logged_in):
            return gr.update(value=0)
        pid = pid_for_selected_row(evt.index, _actor)
        return gr.update(value=pid if pid is not None else 0)

    proc_table.select(on_proc_select, inputs=None, outputs=[kill_pid], api_name=False)

    @guarded("public")
    def _on_timer_cfg(active: bool, sec: float, profile: gr.OAuthProfile | None = None, request: gr.Request | None = None) -> Any:
        return gr.Timer(float(sec or 3.0), active=bool(active))

    tm_auto.change(_on_timer_cfg, inputs=[tm_auto, tm_interval], outputs=[tm_timer], api_name=False)
    tm_interval.change(_on_timer_cfg, inputs=[tm_auto, tm_interval], outputs=[tm_timer], api_name=False)

    @guarded("public")
    def ui_tm_refresh(
        lang: str, unlocked: bool, only_w: bool, sort_b: str, lim: int, cat: str, current_attach_id: str = "",
        profile: gr.OAuthProfile | None = None, request: gr.Request | None = None, _actor: Actor = VISITOR_ACTOR,
    ):
        lang = _norm_lang(lang)
        jobs = list_jobs_for(_actor, include_finished=True)
        job_rows = [[j["job_id"], j["kind"], j["status"], j["run_mode"], j["pct"], j["elapsed_s"], j["title"]] for j in jobs]
        att = attach_job(current_attach_id, _actor) if current_attach_id else None
        att_log_u = gr.update(value=att["log"]) if att and att.get("ok") else gr.update()
        return (
            render_header(lang, unlocked, _actor),
            hardware_html(lang, find_blender() if _actor.is_owner else None, _loaded_models(), store.status(), _actor),
            instances_html(lang, _actor) if _actor.can_view_instances else "",
            {"headers": [tr(k, lang) for k in PROC_HEADER_KEYS], "data": process_rows(only_workloads=only_w, sort_by=sort_b, limit=lim, category=cat, lang=lang, actor=_actor)},
            {"headers": JOB_COLS, "data": job_rows},
            att_log_u,
        )

    tm_refresh_inputs = [lang_radio, gpu_unlock, tm_only, tm_sort, tm_limit, tm_cat, attach_job_id]
    tm_refresh_outputs = [header_live, tm_hw_html, tm_instances_html, proc_table, my_jobs_table, attach_log]
    tm_timer.tick(ui_tm_refresh, inputs=tm_refresh_inputs, outputs=tm_refresh_outputs, api_name=False)
    tm_refresh_btn.click(ui_tm_refresh, inputs=tm_refresh_inputs, outputs=tm_refresh_outputs, api_name=False)
    tm_sort.change(ui_tm_refresh, inputs=tm_refresh_inputs, outputs=tm_refresh_outputs, api_name=False)
    tm_cat.change(ui_tm_refresh, inputs=tm_refresh_inputs, outputs=tm_refresh_outputs, api_name=False)
    tm_only.change(ui_list_processes, inputs=[tm_only, tm_sort, tm_limit, lang_radio, tm_cat], outputs=[proc_table], api_name="list_processes")

    @guarded("self_job")
    def _on_job_row(evt: gr.SelectData, profile: gr.OAuthProfile | None = None, request: gr.Request | None = None, _actor: Actor = VISITOR_ACTOR):
        rv = getattr(evt, "row_value", None)
        jid = str(rv[0]) if isinstance(rv, (list, tuple)) and rv else ""
        att = attach_job(jid, _actor) if jid else {"ok": False}
        return jid, (att.get("log", "") if att.get("ok") else "")

    my_jobs_table.select(_on_job_row, outputs=[attach_job_id, attach_log], api_name=False)

    @guarded("self_job")
    def _do_attach(jid: str, profile: gr.OAuthProfile | None = None, request: gr.Request | None = None, _actor: Actor = VISITOR_ACTOR):
        res = attach_job(jid, _actor)
        return res.get("log", ""), ("[OK] attached" if res.get("ok") else res.get("error", ""))

    @guarded("self_job")
    def _do_stop(jid: str, conf: bool, profile: gr.OAuthProfile | None = None, request: gr.Request | None = None, _actor: Actor = VISITOR_ACTOR):
        # Der äußere Guard hat OAuth/Agent-Identität bereits frisch geprüft. NICHT den nochmals
        # geguardeten API-Handler ohne garantierte Browser-Injektion aufrufen (sonst Visitor-Deny).
        # stop_job() prüft die Actor-Eigentümerschaft zusätzlich direkt an der Registry.
        if not conf:
            audit_denied("stop_job", _actor, "missing_confirm")
            res = {"message": "[ABORTED] confirm=True erforderlich / confirm=True required."}
        elif not (jid or "").strip():
            res = {"message": "[ABORTED] Job-ID fehlt / job ID required. Erst Zeile in 'Meine Jobs' auswählen."}
        else:
            res = stop_job(jid, _actor)
        return res.get("message", ""), gr.update(value=False)

    attach_btn.click(_do_attach, inputs=[attach_job_id], outputs=[attach_log, attach_msg], api_name=False)
    # Not-Aus darf nicht hinter langem Render/Task in der Queue warten; Registry/Actor bleibt serverseitig geprüft.
    stop_btn.click(_do_stop, inputs=[attach_job_id, stop_confirm], outputs=[attach_msg, stop_confirm], api_name=False, queue=False)
    b_att = gr.Button(visible=False)
    b_att.click(ui_attach_job, inputs=[attach_job_id], outputs=[mb_out_api], api_name="attach_job")
    b_stop = gr.Button(visible=False)
    b_stop.click(ui_stop_job, inputs=[attach_job_id, stop_confirm], outputs=[mb_out_api], api_name="stop_job")
    b_myjobs = gr.Button(visible=False)
    b_myjobs.click(ui_list_my_jobs, outputs=[mb_out_api], api_name="list_my_jobs")

    @guarded("public", api="kill_process")
    def ui_kill_api(
        pid: float, signal_name: str = "SIGTERM", confirm_kill: bool = False, only_workloads: bool = False,
        sort_by: str = "category", session_unlock: bool = False, lang: str = DEFAULT_LANG, category: str = "all",
        profile: gr.OAuthProfile | None = None, request: gr.Request | None = None, _actor: Actor = VISITOR_ACTOR,
    ):
        lang = _norm_lang(lang)
        if not (_actor.can_admin or (_actor.is_hf_logged_in and get_config().guest_can_execute)):
            audit_denied("kill_process", _actor, "owner_only")
            return _locked_msg("owner_only", lang), gr.update(), render_header(lang, False, _actor)
        msg = kill_process(int(pid or 0), signal_name=signal_name, confirm_kill=confirm_kill, lang=lang, actor=_actor)
        if not msg.startswith("[OK]") and not msg.startswith("[INFO]") and not msg.startswith("[HINWEIS]") and not msg.startswith("[NOTICE]"):
            audit_denied("kill_process", _actor, "kill_refused")
        time.sleep(0.15)
        rows = {"headers": [tr(k, lang) for k in PROC_HEADER_KEYS], "data": process_rows(only_workloads=only_workloads, sort_by=sort_by, limit=40, category=category, lang=lang, actor=_actor)}
        return msg, rows, render_header(lang, session_unlock, _actor)

    kill_btn.click(
        ui_kill_api, inputs=[kill_pid, kill_sig, kill_confirm, tm_only, tm_sort, gpu_unlock, lang_radio, tm_cat],
        outputs=[kill_msg, proc_table, header_live], api_name="kill_process",
    )
    tm_snap_btn.click(ui_tm_snapshot, inputs=[lang_radio, tm_only, tm_sort, tm_limit, tm_cat], outputs=[health_json], api_name="tm_snapshot")
    health_btn.click(ui_health, inputs=[gpu_unlock, lang_radio], outputs=[health_json], api_name="health")
    health_btn.click(ui_tm_refresh, inputs=tm_refresh_inputs, outputs=tm_refresh_outputs, api_name=False)

    # ---------------- Showcase-Stepper Events ----------------
    @guarded("public")
    def _sc_render(step: float, lang: str, profile: gr.OAuthProfile | None = None, request: gr.Request | None = None, _actor: Actor = VISITOR_ACTOR):
        lang = _norm_lang(lang)
        info = ui_showcase_content(int(step or 0), lang, profile=profile, request=request)
        idx = info["step"]
        total = max(1, info["total_steps"])
        role_txt = (
            tr("sc_role_owner", lang) if _actor.is_owner
            else (tr("sc_role_guest", lang) if _actor.is_hf_logged_in else tr("sc_role_anon", lang))
        )
        if not get_config().showcase_active:
            banner_txt = tr("showcase_disabled_note", lang)
        else:
            banner_txt = role_txt
        return (
            gr.update(value=idx),
            f"### {info['step_title']} ({idx + 1}/{total})",
            info["markdown"],
            gr.update(visible=bool(info["has_scene"])),
            banner_txt,
            info,
            gr.update(interactive=idx > 0),
            gr.update(interactive=idx < total - 1),
        )

    sc_outputs = [sc_step_state, sc_step_title, sc_md, sc_load_scene_btn, showcase_status_md, sc_json, sc_prev, sc_next]

    @guarded("public")
    def _sc_next(step: float, lang: str, profile: gr.OAuthProfile | None = None, request: gr.Request | None = None):
        return _sc_render(float(step or 0) + 1, lang, profile=profile, request=request)

    @guarded("public")
    def _sc_prev(step: float, lang: str, profile: gr.OAuthProfile | None = None, request: gr.Request | None = None):
        return _sc_render(float(step or 0) - 1, lang, profile=profile, request=request)

    @guarded("public")
    def _sc_lang(lang: str, step: float, profile: gr.OAuthProfile | None = None, request: gr.Request | None = None):
        return _sc_render(step, lang, profile=profile, request=request)

    sc_next.click(_sc_next, inputs=[sc_step_state, lang_radio], outputs=sc_outputs, api_name=False)
    sc_prev.click(_sc_prev, inputs=[sc_step_state, lang_radio], outputs=sc_outputs, api_name=False)
    @guarded("public")
    def _select_blender_tab(profile: gr.OAuthProfile | None = None, request: gr.Request | None = None) -> Any:
        return gr.update(selected="blender")

    sc_load_scene_btn.click(ui_showcase_load_scene, inputs=[sc_step_state], outputs=[blend_code], api_name=False)
    sc_load_scene_btn.click(_select_blender_tab, outputs=[main_tabs], api_name=False)
    b_sc = gr.Button(visible=False)
    b_sc.click(ui_showcase_content, inputs=[sc_step_state, lang_radio], outputs=[sc_json], api_name="showcase_content")

    # ---------------- Verify-First Load & Sprache ----------------
    all_i18n = i18n_components()

    def _verify_banner_text(lang: str, actor: Actor) -> str:
        if actor.is_owner:
            return tr("verify_owner_ok", lang, user=actor.display_name, via=actor.auth_via, mode=get_config().debug_mode)
        if actor.is_hf_logged_in:
            return tr("verify_guest_ok", lang, user=actor.display_name)
        if get_config().showcase_active:
            return tr("verify_showcase_anon", lang)
        return tr("verify_private_anon", lang)

    def _settings_info(lang: str, actor: Actor) -> str:
        if not actor.is_owner:
            return ""
        st = store.status()
        scfg = get_config()
        layout = (
            f"`{PUBLIC_ROOT}/` (public: `{st.get('public_mode')}`, Schreiben nur Owner), `home/owner/`, `agent/`, `btmp/`, "
            "`logs/`, `modules/`, `bucket_rules/`, `dumps/`, `backups/<ts>/`, `docs/`, `tools/`, `misc/`."
        )
        pub_txt = f"{st.get('public_mount_path') or st.get('public_bucket_id') or 'fallback'}"
        if lang == "en":
            return (
                f"**Owner** · user `{st['hf_user'] or '—'}` · private bucket `{st['bucket_id'] or '—'}` ({st['mount_path'] or 'API'}) · "
                f"public `{pub_txt}` · dataset `{st['dataset_repo'] or 'off'}` · "
                f"`SPACE_DEBUG_MODE={scfg.debug_mode}` · `SHOW_USER_INSTANCE_IN_UI={str(scfg.show_user_instances).lower()}`\n\n{layout}"
            )
        return (
            f"**Owner** · User `{st['hf_user'] or '—'}` · Privat-Bucket `{st['bucket_id'] or '—'}` ({st['mount_path'] or 'API'}) · "
            f"Public `{pub_txt}` · Dataset `{st['dataset_repo'] or 'aus'}` · "
            f"`SPACE_DEBUG_MODE={scfg.debug_mode}` · `SHOW_USER_INSTANCE_IN_UI={str(scfg.show_user_instances).lower()}`\n\n{layout}"
        )

    # Reihenfolge der Load-Outputs (muss exakt zu load_outputs passen!):
    LOAD_FIXED_COUNT = 38

    @guarded("public")
    def on_load(profile: gr.OAuthProfile | None = None, request: gr.Request | None = None, _actor: Actor = VISITOR_ACTOR):
        try:
            # Fehlendes Profil / Fehler -> fail-closed Visitor (bereits durch Guard sichergestellt)
            header = request.headers.get("accept-language") if request and hasattr(request, "headers") else None
            pref_lang = STATE["cfg"].get("language") if _actor.is_owner else "auto"
            lang = resolve_language(pref_lang, header)
            is_owner = _actor.is_owner
            scfg = get_config()
            svals = _settings_values(_actor)
            return [
                health_payload(lang, False, _actor),                          # 0 health_json
                _verify_banner_text(lang, _actor),                            # 1 verify_banner
                _settings_info(lang, _actor),                                 # 2 settings_info_md
                render_header(lang, False, _actor),                           # 3 header_live
                hardware_html(lang, find_blender() if is_owner else None, _loaded_models(), store.status(), _actor),  # 4 tm_hw_html
                instances_html(lang, _actor) if _actor.can_view_instances else "",  # 5 tm_instances_html
                store.list_tree(actor=_actor),                                # 6 tree_json
                _sc_render(0, lang, profile=profile, request=request)[2],     # 7 sc_md
                gr.update(visible=True),                                      # 8 tab_blender
                gr.update(visible=is_owner),                                  # 9 tab_image
                gr.update(visible=is_owner),                                  # 10 tab_runner
                gr.update(visible=True),                                      # 11 tab_files
                gr.update(visible=is_owner),                                  # 12 tab_settings
                gr.update(visible=scfg.showcase_active),                      # 13 tab_showcase
                gr.update(visible=is_owner or _actor.is_hf_logged_in),        # 14 kill_group
                gr.update(visible=is_owner),                                  # 15 publish_row
                gr.update(visible=is_owner),                                  # 16 cleanup_acc
                gr.update(visible=is_owner and scfg.debug_mode in {"true", "dev"}),  # 17 raw_acc
                gr.update(visible=is_owner),                                  # 18 blend_assets
                gr.update(visible=is_owner),                                  # 19 blend_metrics_opt
                gr.update(visible=is_owner),                                  # 20 blend_install_btn
                gr.update(visible=is_owner),                                  # 21 blend_metrics_acc
                gr.update(choices=_model_choices(_actor), value=svals[0]),    # 22 img_model
                gr.update(choices=_model_choices(_actor), value=svals[0]),    # 23 set_model
                gr.update(value=svals[1]),                                    # 24 set_steps
                gr.update(value=svals[2]),                                    # 25 set_guid
                gr.update(value=svals[3]),                                    # 26 set_w
                gr.update(value=svals[4]),                                    # 27 set_h
                gr.update(value=svals[5]),                                    # 28 set_lang
                gr.update(value=svals[6]),                                    # 29 set_b_samples
                gr.update(value=svals[7]),                                    # 30 set_b_dev
                gr.update(value=svals[8]),                                    # 31 set_b_res
                gr.update(value=svals[9]),                                    # 32 set_auto
                gr.update(value=svals[10] if is_owner else ""),               # 33 set_prefix
                gr.update(value="home/owner/" if is_owner else f"{PUBLIC_ROOT}/"),  # 34 files_prefix
                gr.update(value=svals[6]),                                    # 35 blend_samples
                gr.update(value=svals[8]),                                    # 36 blend_res
                gr.update(value=lang),                                        # 37 lang_radio
                *i18n_updates(lang),
            ]
        except Exception as exc:  # noqa: BLE001 – fail-closed: niemals private Sichtbarkeit bei Fehlern!
            log.warning("on_load Fehler -> Gast-Fallback: %s", scrub(type(exc).__name__))
            return _guest_load_fallback()

    def _guest_load_fallback() -> list[Any]:
        lang = DEFAULT_LANG
        svals = _settings_values(VISITOR_ACTOR)
        vis_false = gr.update(visible=False)
        vis_true = gr.update(visible=True)
        return [
            health_payload(lang, False, VISITOR_ACTOR), _verify_banner_text(lang, VISITOR_ACTOR), "",
            render_header(lang, False, VISITOR_ACTOR), hardware_html(lang, None, [], {}, VISITOR_ACTOR), "",
            store.list_tree(actor=VISITOR_ACTOR), "",
            vis_true, vis_false, vis_false, vis_true, vis_false, gr.update(visible=get_config().showcase_active),
            vis_false, vis_false, vis_false, vis_false, vis_false, vis_false, vis_false, vis_false,
            gr.update(choices=list(DEFAULT_SUGGESTIONS), value=svals[0]),
            gr.update(choices=list(DEFAULT_SUGGESTIONS), value=svals[0]),
            *[gr.update(value=v) for v in svals[1:10]],
            gr.update(value=""), gr.update(value=f"{PUBLIC_ROOT}/"),
            gr.update(value=svals[6]), gr.update(value=svals[8]), gr.update(value=lang),
            *i18n_updates(lang),
        ]

    @guarded("public")
    def on_lang_change(lang: str, unlocked: bool, step: float, profile: gr.OAuthProfile | None = None, request: gr.Request | None = None, _actor: Actor = VISITOR_ACTOR):
        lang = _norm_lang(lang)
        sc_res = _sc_render(step, lang, profile=profile, request=request)
        return [
            health_payload(lang, unlocked if _actor.is_owner else False, _actor),
            _verify_banner_text(lang, _actor),
            _settings_info(lang, _actor),
            render_header(lang, unlocked if (_actor.is_owner or _actor.is_hf_logged_in) else False, _actor),
            hardware_html(lang, find_blender() if _actor.is_owner else None, _loaded_models(), store.status(), _actor),
            instances_html(lang, _actor) if _actor.can_view_instances else "",
            store.list_tree(actor=_actor),
            sc_res[2], sc_res[1], sc_res[4],
            *i18n_updates(lang),
        ]

    load_outputs = [
        health_json, verify_banner, settings_info_md, header_live, tm_hw_html, tm_instances_html, tree_json, sc_md,
        tab_blender, tab_image, tab_runner, tab_files, tab_settings, tab_showcase,
        kill_group, publish_row, cleanup_acc, raw_acc, blend_assets, blend_metrics_opt, blend_install_btn, blend_metrics_acc,
        img_model, set_model, set_steps, set_guid, set_w, set_h, set_lang, set_b_samples, set_b_dev, set_b_res, set_auto, set_prefix,
        files_prefix, blend_samples, blend_res, lang_radio, *all_i18n,
    ]
    demo.load(on_load, inputs=None, outputs=load_outputs, api_name=False)
    demo.load(_sc_render, inputs=[sc_step_state, lang_radio], outputs=sc_outputs, api_name=False)
    lang_outputs = [health_json, verify_banner, settings_info_md, header_live, tm_hw_html, tm_instances_html, tree_json, sc_md, sc_step_title, showcase_status_md, *all_i18n]
    lang_radio.change(on_lang_change, inputs=[lang_radio, gpu_unlock, sc_step_state], outputs=lang_outputs, api_name=False)

    @guarded("public")
    def _on_unlock(unlocked: bool, lang: str, profile: gr.OAuthProfile | None = None, request: gr.Request | None = None, _actor: Actor = VISITOR_ACTOR) -> str:
        return render_header(_norm_lang(lang), unlocked, _actor)

    gpu_unlock.change(_on_unlock, inputs=[gpu_unlock, lang_radio], outputs=[header_live], api_name=False)

    save_btn.click(ui_save_settings, inputs=setting_inputs, outputs=[settings_msg], api_name="save_settings")
    _UI_SETTING_INPUTS.extend(setting_inputs)
    globals()["_UI_SETTINGS_MSG"] = settings_msg
    reload_btn.click(ui_reload_settings, inputs=None, outputs=_ALL_RELOAD_TARGETS(), api_name="reload_settings")
    export_btn.click(ui_export_backup, inputs=setting_inputs, outputs=[export_file, export_msg], api_name="export_backup")
    import_btn.click(ui_import_backup, inputs=[import_file, lang_radio], outputs=[settings_msg, *setting_inputs], api_name="import_backup")

    studio_targets = [img_model, img_steps, img_guid, img_w, img_h, blend_samples, blend_device, blend_res]
    studio_keys = ["image_model", "image_steps", "image_guidance", "image_width", "image_height", "blender_samples", "blender_device", "blender_resolution_pct"]

    @guarded("owner", on_deny=lambda r, a: [gr.update() for _ in range(8)])
    def _push_studios(*vals: Any, profile: gr.OAuthProfile | None = None, request: gr.Request | None = None) -> list[Any]:
        applied = _apply_settings(*vals[:11], push=False)
        return [applied[k] for k in studio_keys]

    @guarded("owner", on_deny=lambda r, a: [gr.update() for _ in range(8)])
    def _pull_studios(profile: gr.OAuthProfile | None = None, request: gr.Request | None = None) -> list[Any]:
        return [STATE["cfg"][k] for k in studio_keys]

    save_btn.click(_push_studios, inputs=setting_inputs, outputs=studio_targets, api_name=False)
    reload_btn.click(_pull_studios, outputs=studio_targets, api_name=False)
    import_btn.click(_pull_studios, outputs=studio_targets, api_name=False)

# Queue IMMER auf Modulebene (HF importiert app.py selbst -> __main__ greift dort nicht!).
demo.queue(max_size=64, default_concurrency_limit=4)

if __name__ == "__main__":
    demo.launch()
