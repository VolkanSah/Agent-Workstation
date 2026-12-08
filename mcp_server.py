"""Lokaler MCP-Stdio-Server für HF Agent Workstation Spaces (beliebige MCP-kompatible Clients).

Verbindet sich **lazy** über `agent_client.StudioClient` erst beim ersten Tool-Call.
Kompatibel mit dem offiziellen MCP-Python-SDK **1.x (`FastMCP`)** und **2.x (`MCPServer`)**.

Start / Run:
  pip install -r requirements-client.txt
  export AGENT_HF_TOKEN="<INPUT_HF_TOKEN>"
  export AGENT_SPACE_ID="<INPUT_SPACE_ID>"
  python3 mcp_server.py          # oder: python3 agent_client.py mcp

Der Token verbleibt lokal in der Prozess-Umgebung und wird niemals in URLs, Logs oder Tool-Antworten ausgegeben.
"""
from __future__ import annotations

import base64
import contextlib
import functools
import io
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Callable

# Telemetrie/Analytics vor dem Import von huggingface_hub/gradio_client abschalten (keine Fremd-Requests beim MCP-Start).
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("GRADIO_ANALYTICS_ENABLED", "False")

with contextlib.redirect_stdout(sys.stderr):
    try:  # mcp >= 2.0
        from mcp.server.mcpserver import MCPServer as _MCPServer
        from mcp.server.mcpserver.exceptions import ToolError
    except ImportError:  # mcp 1.x
        from mcp.server.fastmcp import FastMCP as _MCPServer
        from mcp.server.fastmcp.exceptions import ToolError

    from mcp.types import ImageContent, TextContent

    from agent_client import DEFAULT_MODEL, StudioClient, StudioClientError


def _clean_stdio_tool(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Stdio-Härtung + transparente Fehlermeldungen für das aufrufende Modell.

    1. Leitet fremde print()-Ausgaben (gradio_client/huggingface_hub) strikt auf stderr um –
       im MCP-Stdio-Transport gehört stdout ausschließlich JSON-RPC.
    2. Wandelt Exceptions in `ToolError` um: MCP maskiert generische Exceptions absichtlich zu
       "Error executing tool ...". `ToolError` reicht die konkrete Ursache (z. B. GPU-Block,
       fehlendes --confirm, fehlende lokale Datei) unmaskiert an Claude/Gemini durch.
    `functools.wraps` erhält Signatur & Type-Hints für die JSON-Schema-Generierung.
    """
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            with contextlib.redirect_stdout(sys.stderr):
                return fn(*args, **kwargs)
        except ToolError:
            raise
        except StudioClientError as exc:
            raise ToolError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 – Verbindungs-/Remote-Fehler lesbar machen (ohne Env-Dump)
            raise ToolError(f"{type(exc).__name__}: {exc}") from exc
    return wrapper


def _tool(*args: Any, **kwargs: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
        return mcp.tool(*args, **kwargs)(_clean_stdio_tool(fn))
    return deco

SERVER_INSTRUCTIONS = """This server connects to a private Hugging Face Gradio Agent Workstation Space (CPU task runner,
portable Blender Cycles, FLUX/SDXL image pipelines, live task manager, persistent /data bucket).
Hardware (ZeroGPU metered / dedicated GPU flat-rate / CPU-only) and usable vCPU/RAM quotas vary per deployment:
ALWAYS read studio_health / studio_task_manager first and size workloads to container limits, never host totals.

MANDATORY OPERATING RULES:
1. CPU FIRST (0 GPU cost): Prefer studio_run_cpu, studio_install_blender, studio_blender_render(device="CPU"),
   studio_preload_model and all file/settings tools.
2. STRICT GPU COST PROTECTION: studio_generate_image, studio_run_gpu, and studio_blender_render(device!="CPU")
   consume metered GPU quota on ZeroGPU (paid overage possible). NEVER call them unless the user has EXPLICITLY
   approved that specific GPU call in the conversation. When approved, pass BOTH session_unlock=True AND
   confirm_gpu=True and use the smallest sensible resolution/steps/timeout.
3. UI PARAMETER RANGES: limit 5..100; width/height 256..2048 (step 64); steps 1..50; guidance 0..15 (step 0.5);
   samples 1..2048; resolution_pct 10..200 (step 10); timeout 10..600 (step 10).
4. KILL SAFETY: studio_kill_process requires confirm=True. Never kill PID 1, the Gradio server, FUSE/hf-mount
   daemons, or another agent's job without asking the user. Processes are categorized: system, app, tools, ai.
5. After a Space rebuild/restart, /tmp is wiped: call studio_install_blender before CPU renders and
   studio_preload_model before studio_generate_image.
6. DUAL-BUCKET LAYOUT: virtual 'public_showcase_files/<key>' routes to the dedicated PUBLIC bucket
   (mount '/public_files', '<user>/public_showcase_files'; fallback '<private>/public_showcase_files/' if no second
   bucket is mounted). It is WORLD-READABLE: only owner-guarded app calls may write/publish/delete there.
   Guests only see 'public_showcase_files/' (manifest.json, index.html demo page, steps/, gallery/).
   Private owner outputs live under 'home/owner/{images,videos,blender,tasks}/<job_id>/', workspaces via Delta-Sync
   in 'home/owner/workspaces/...', agent scratch in 'agent/', transfers in 'btmp/', backups in 'backups/<ts>/'.
   Custom checkpoints (.safetensors), LoRAs and filters in 'modules/' are strictly OWNER-ONLY. Never publish NSFW or secrets.
7. DYNAMIC MODELS (NO WHITELIST): call studio_inspect_model(model_id) first to see pipeline_class, modality
   (image|video), weight_gb and est_ram_gb. Any HF diffusers repo works (FLUX, SDXL, Qwen-Image, Wan video...).
   studio_preload_model runs on CPU (0 GPU): run_mode is 'cold' on first load, 'warm' on cache hit.
8. AGENT <-> BROWSER: studio_my_jobs / studio_attach_job / studio_stop_job track your running jobs so the
   owner can also watch/stop agent-started jobs from a fresh browser session (and vice versa).
9. LOCAL WORKER MAILBOX (PRIVATE KEYS STAY LOCAL!): studio_propose_job creates a proposal on the Space.
   The user reviews the diff LOCALLY, signs with their LOCAL Ed25519 key, and submits via
   studio_submit_signed_envelope. A local worker polls /poll_signed_job with AGENT_WORKER_TOKEN and verifies
   against PUBKEY. Never put private keys in Space secrets or tool arguments.
10. MEDIA TRANSPORT: studio_blender_render and studio_generate_image return a small JPEG thumbnail/poster as
   MCP ImageContent plus JSON with 'uri', 'remote_path'/'durable_prefix', 'run_mode', 'workarounds'. Full
   images/videos stay in the bucket: download via studio_fetch_file or save_local=True only when needed.
11. CLEANUP: studio_cleanup_storage defaults to dry_run (confirm=False) and never touches home/,
   public_showcase_files/, backups/, tools/ or active jobs. Public-bucket cleanup uses studio_cleanup_public
   (default confirm=False DRY-RUN; allowed prefixes gallery/, pages/, uploads/, tmp/, agent/, btmp/; max 200/run;
   core manifest.json, index.html and steps/ are always protected). Run dry-run first, then confirm=True only
   when the matched list is intended.
"""

mcp = _MCPServer("agent-workstation", instructions=SERVER_INSTRUCTIONS)
_CLIENT: StudioClient | None = None


def get_studio() -> StudioClient:
    """Lazy Singleton – verhindert Verbindungsaufbau bereits beim MCP-Handshake (`tools/list`)."""
    global _CLIENT
    if _CLIENT is None:
        with contextlib.redirect_stdout(sys.stderr):
            _CLIENT = StudioClient()
    return _CLIENT


def _clean(overrides: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in overrides.items() if v is not None}


def _media_result(res: dict[str, Any], *, kind: str) -> list[Any]:
    """Gibt [ImageContent(384px-JPEG-Thumb), TextContent(JSON mit URI & fetch_path)] zurück.

    Spart Bandbreite/RAM: Vollbilder & Videos bleiben im Bucket (`studio_fetch_file` bei Bedarf).
    """
    temp_img = res.pop("_temp_image", None)
    blocks: list[Any] = []
    if temp_img and Path(temp_img).is_file():
        try:
            from PIL import Image

            with Image.open(temp_img) as im:
                im = im.convert("RGB")
                im.thumbnail((384, 384))
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=82, optimize=True)
            blocks.append(ImageContent(type="image", data=base64.b64encode(buf.getvalue()).decode("ascii"), mimeType="image/jpeg"))
            res["thumbnail"] = {"mime_type": "image/jpeg", "max_px": 384, "bytes": buf.tell()}
        except Exception as exc:  # noqa: BLE001
            res["thumbnail_error"] = str(exc)
    if res.get("durable_prefix"):
        res["fetch_hint"] = f"studio_fetch_file(remote_path='{res['durable_prefix']}/<dateiname>') bzw. latest_alias='{res.get('latest_alias')}'"
    res["kind"] = kind
    blocks.append(TextContent(type="text", text=json.dumps(res, indent=2, ensure_ascii=False, default=str)))
    return blocks


# ---------------------------------------------------------------- System / TM
@_tool()
def studio_health(session_unlock: bool = False) -> dict[str, Any]:
    """Return Space runtime mode (zerogpu/dedicated-gpu/cpu), hardware quotas, storage status and loaded models. FREE (CPU)."""
    return get_studio().health(session_unlock=session_unlock)


@_tool()
def studio_task_manager(
    only_workloads: bool = False, sort_by: str = "category", limit: int = 25, category: str = "all"
) -> dict[str, Any]:
    """Live task manager snapshot: container CPU, Heap(anon) vs reclaimable Page-Cache(file) RAM, instances (if SHOW_USER_INSTANCE_IN_UI), and processes grouped by category ('all'|'system'|'app'|'tools'|'ai'). FREE (CPU)."""
    return get_studio().top(only_workloads=only_workloads, sort_by=sort_by, limit=limit, category=category)


@_tool()
def studio_list_processes(
    only_workloads: bool = False, sort_by: str = "category", limit: int = 40, category: str = "all"
) -> list[dict[str, Any]]:
    """List processes (pid, category, name, cpu_pct, pss_mib, actor, job_id, protected, cmdline). category: all/system/app/tools/ai. Guests never see owner cmdlines. FREE (CPU)."""
    return get_studio().list_processes(only_workloads=only_workloads, sort_by=sort_by, limit=limit, category=category)


@_tool()
def studio_kill_process(
    pid: int, signal_name: str = "SIGTERM", confirm: bool = False
) -> dict[str, Any]:
    """Terminate a process by PID (SIGTERM default, SIGKILL optional). Requires confirm=True. PID 1 and server processes are protected. Ask the user before killing another agent's job. FREE (CPU)."""
    return get_studio().kill_process(pid=pid, signal_name=signal_name, confirm=confirm)


# ------------------------------------------------------------ CPU & Blender
@_tool()
def studio_run_cpu(
    command: str,
    files_zip: str | None = None,
    timeout: int = 120,
    sync_prefix: str = "",
    collect_metrics: bool = False,
) -> dict[str, Any]:
    """Run a shell/python command on the Space CPU container (0 GPU cost; allowlist child env without secrets; cgroup thread limits). Optional files_zip is checked against zip-slip; sync_prefix (e.g. 'home/owner/workspaces/project') uses Delta-Sync of changed files only. Timeout: 10..600 step 10 kills the whole process group (SIGTERM->SIGKILL) and returns partial logs (exit_code=124)."""
    return get_studio().run_cpu(command=command, files_zip=files_zip, timeout=timeout, sync_prefix=sync_prefix, collect_metrics=collect_metrics)


@_tool()
def studio_install_blender() -> dict[str, Any]:
    """Ensure portable Blender 4.5 LTS is available at /tmp/blender/blender (restores from /data/tools cache in seconds after a restart). FREE (CPU)."""
    return get_studio().install_blender()


@_tool()
def studio_blender_render(
    script_code: str = "",
    script_path: str | None = None,
    assets_zip: str | None = None,
    samples: int = 32,
    device: str = "CPU",
    resolution_pct: int = 100,
    frame_start: int = 1,
    frame_end: int = 1,
    session_unlock: bool = False,
    confirm_gpu: bool = False,
    collect_metrics: bool = False,
    save_local: bool = False,
) -> list[Any]:
    """Render a Blender Python scene with Cycles. DEFAULT device='CPU' uses all usable cgroup vCPU threads and costs 0 GPU seconds (core bpy only under --factory-startup). Render settings & output path are re-enforced AFTER your script; if your script already rendered images, they are collected instead of re-rendering. Returns a 384px JPEG thumbnail as ImageContent + JSON with bucket URI/fetch_hint/workarounds/metrics. Set save_local=True to also save full frames+ZIP locally. Any device != 'CPU' uses METERED GPU (explicit user approval + session_unlock=True AND confirm_gpu=True)."""
    res = get_studio().blender_render(
        script_code=script_code or None,
        script_path=script_path,
        assets_zip=assets_zip,
        samples=samples,
        device=device,
        resolution_pct=resolution_pct,
        frame_start=frame_start,
        frame_end=frame_end,
        session_unlock=session_unlock,
        confirm_gpu=confirm_gpu,
        collect_metrics=collect_metrics,
        save_local=save_local,
    )
    return _media_result(res, kind="blender_render")


# ------------------------------------------------------------ Image Studio
@_tool()
def studio_preload_model(
    model_id: str = DEFAULT_MODEL,
    loras: list[dict[str, Any]] | None = None,
    family_hint: str = "",
) -> dict[str, Any]:
    """Preload a model onto CPU RAM in the main process (0 GPU cost, container RAM guard + LRU cache). Supports HF diffusers repos ('stabilityai/sdxl-turbo'), Qwen-Image, and owner-only single-file checkpoints ('owner/repo::file.safetensors' or 'modules/checkpoints/x.safetensors') plus owner-only LoRAs [{'source': 'modules/loras/x.safetensors', 'scale': 0.8}]. family_hint: flux|sdxl|sd15|qwen."""
    return get_studio().preload_model(model_id=model_id, loras=loras, family_hint=family_hint)


@_tool()
def studio_unload_models() -> dict[str, Any]:
    """Unload all cached diffusion models/LoRAs from main-process RAM (releases hooks, gc.collect + malloc_trim) and reports anon Heap before/after in GiB vs reclaimable file cache. Never hangs on an active preload. FREE (CPU)."""
    return get_studio().unload_models()


@_tool()
def studio_generate_image(
    prompt: str,
    model_id: str = DEFAULT_MODEL,
    negative_prompt: str = "",
    width: int = 512,
    height: int = 512,
    steps: int = 2,
    guidance: float = 0.0,
    seed: int = -1,
    session_unlock: bool = False,
    confirm_gpu: bool = False,
    loras: list[dict[str, Any]] | None = None,
    filter_name: str = "default",
    save_local: bool = False,
    family_hint: str = "",
    num_frames: int = 17,
) -> list[Any]:
    """[METERED GPU - COSTS QUOTA/MONEY] Generate an image OR video with any HF diffusers pipeline (FLUX/SDXL/Qwen-Image/Wan/custom checkpoint). Call studio_inspect_model & studio_preload_model first (free CPU). ONLY call after explicit user approval for THIS GPU call; requires BOTH session_unlock=True AND confirm_gpu=True. Ranges: width/height 256..2048 (step 64), steps 1..50, guidance 0..15 (step 0.5), seed=-1 random, num_frames 1..81 (video). Returns 384px JPEG thumbnail/poster as ImageContent + JSON with URI/fetch_hint/run_mode; full MP4 stays in bucket unless save_local=True."""
    res = get_studio().generate_image(
        prompt=prompt,
        model_id=model_id,
        negative_prompt=negative_prompt,
        width=width,
        height=height,
        steps=steps,
        guidance=guidance,
        seed=seed,
        session_unlock=session_unlock,
        confirm_gpu=confirm_gpu,
        loras=loras,
        filter_name=filter_name,
        save_local=save_local,
        family_hint=family_hint,
        num_frames=num_frames,
    )
    return _media_result(res, kind="generate_video" if res.get("modality") == "video" else "generate_image")


@_tool()
def studio_run_gpu(
    command: str,
    files_zip: str | None = None,
    timeout: int = 30,
    sync_prefix: str = "",
    session_unlock: bool = False,
    confirm_gpu: bool = False,
    collect_metrics: bool = False,
) -> dict[str, Any]:
    """[METERED GPU - COSTS QUOTA/MONEY] Run a shell command inside a @spaces.GPU worker with real CUDA access. ONLY after explicit user approval for this call; requires session_unlock=True AND confirm_gpu=True. Timeout is capped at server AGENT_MAX_GPU_DURATION (default 120s). Prefer studio_run_cpu whenever possible."""
    return get_studio().run_gpu(
        command=command,
        files_zip=files_zip,
        timeout=timeout,
        sync_prefix=sync_prefix,
        session_unlock=session_unlock,
        confirm_gpu=confirm_gpu,
        collect_metrics=collect_metrics,
    )


# ------------------------------------------------------------ Files, Tree, Publish, Retention & Jobs
@_tool()
def studio_list_files(prefix: str = "home/owner/") -> list[dict[str, Any]]:
    """List files in the persistent bucket under prefix ('home/owner/', 'public_showcase_files/', 'agent/', 'backups/'). Uses bucket_rules/index.json (fast, no full recursive FUSE scan). Guests can only list 'public_showcase_files/' or their own home. FREE (CPU)."""
    return get_studio().list_files(prefix=prefix)


@_tool()
def studio_list_tree(prefix: str = "", depth: int = 2) -> list[dict[str, Any]]:
    """Browse the Linux-style bucket tree (public_showcase_files/, home/, agent/, btmp/, logs/, modules/, bucket_rules/, backups/, tools/, misc/). Guests only see 'public_showcase_files/' + own home. FREE (CPU)."""
    return get_studio().list_tree(prefix=prefix, depth=depth)


@_tool()
def studio_publish_file(remote_path: str, make_public: bool = True) -> dict[str, Any]:
    """OWNER-ONLY: copy an owner file into the PUBLIC showcase bucket as 'public_showcase_files/gallery/<hash8>_<name>' (make_public=True, no private folder structure leaked) so visitors can see/download it, or remove it again (make_public=False). Never publish secrets, NSFW or private user data. FREE (CPU)."""
    return get_studio().publish_file(remote_path=remote_path, make_public=make_public)


@_tool()
def studio_cleanup_storage(
    keep_last: int = 30,
    max_age_hours: float = 24.0,
    include_bucket: bool = True,
    confirm: bool = False,
) -> dict[str, Any]:
    """OWNER-ONLY retention for /tmp/agent_work and bucket 'agent/' & 'btmp/' job folders. DEFAULT confirm=False is a DRY-RUN (deletes nothing). Active jobs, home/, public_showcase_files/, backups/, tools/, modules/ are always protected."""
    return get_studio().cleanup_storage(
        keep_last=keep_last, max_age_hours=max_age_hours, include_bucket=include_bucket, confirm=confirm
    )


@_tool()
def studio_cleanup_public(
    prefix: str = "gallery/",
    older_than_hours: float = 0.0,
    confirm: bool = False,
) -> dict[str, Any]:
    """OWNER/AGENT-ONLY cleanup of the PUBLIC showcase bucket ('public_showcase_files/' -> '/public_files'). DEFAULT confirm=False is a DRY-RUN. Allowed prefixes: 'gallery/', 'pages/', 'uploads/', 'tmp/', 'agent/', 'btmp/' (or one file inside them). 'manifest.json', 'index.html' and 'steps/' are always protected; max 200 files per call. FREE (CPU)."""
    return get_studio().cleanup_public(prefix=prefix, older_than_hours=older_than_hours, confirm=confirm)


@_tool()
def studio_fetch_file(remote_path: str, dest: str | None = None) -> dict[str, Any]:
    """Download a file from the bucket (accepts 'home/owner/...', 'public_showcase_files/...' or 'hf://buckets/<INPUT_BUCKET_ID>/<path>') to the local machine. Guests can only fetch 'public_showcase_files/...' or their own home. FREE (CPU)."""
    return get_studio().fetch_file(remote_path=remote_path, dest=dest)


@_tool()
def studio_list_jobs(sync: bool = False) -> list[dict[str, Any]]:
    """Return recent job history (timestamp, kind, status, parsed details). Set sync=True to pull latest history from storage first. FREE (CPU)."""
    return get_studio().list_jobs(sync=sync)


# ------------------------------------------------------------ Settings & Backup
@_tool()
def studio_save_settings(
    image_model: str | None = None,
    image_steps: int | None = None,
    image_guidance: float | None = None,
    image_width: int | None = None,
    image_height: int | None = None,
    language: str | None = None,
    blender_samples: int | None = None,
    blender_device: str | None = None,
    blender_resolution_pct: int | None = None,
    auto_upload_outputs: bool | None = None,
    bucket_prefix: str | None = None,
) -> dict[str, Any]:
    """Save Space default settings. Unspecified fields KEEP their currently persisted values (read via reload first). FREE (CPU)."""
    overrides = _clean({
        "image_model": image_model,
        "image_steps": image_steps,
        "image_guidance": image_guidance,
        "image_width": image_width,
        "image_height": image_height,
        "language": language,
        "blender_samples": blender_samples,
        "blender_device": blender_device,
        "blender_resolution_pct": blender_resolution_pct,
        "auto_upload_outputs": auto_upload_outputs,
        "bucket_prefix": bucket_prefix,
    })
    return get_studio().save_settings(**overrides)


@_tool()
def studio_reload_settings() -> dict[str, Any]:
    """Reload persisted settings from storage and return them as a clean dictionary. FREE (CPU)."""
    return get_studio().reload_settings()


@_tool()
def studio_export_backup(dest: str | None = None) -> dict[str, Any]:
    """Export current persisted config + job history + AGENTS.md as a local ZIP backup (never contains tokens/secrets). FREE (CPU)."""
    return get_studio().export_backup(dest=dest)


@_tool()
def studio_import_backup(file_path: str) -> dict[str, Any]:
    """Import a previously exported backup ZIP or config.json from a local path. FREE (CPU)."""
    return get_studio().import_backup(file_path=file_path)


# ------------------------------------------------------------ Dynamische Modelle & Agent<->Browser Jobs
@_tool()
def studio_inspect_model(model_id: str, family_hint: str = "") -> dict[str, Any]:
    """Inspect any HF model repo WITHOUT loading weights: resolves pipeline_class from model_index.json, modality (image|video), total safetensors weight_gb and estimated container RAM (est_ram_gb). Call before studio_preload_model. FREE (CPU)."""
    return get_studio().inspect_model(model_id=model_id, family_hint=family_hint)


@_tool()
def studio_my_jobs() -> list[dict[str, Any]]:
    """List running & recent jobs of YOUR actor identity (owner sees all agent + browser jobs; guests only their own). Use job_id with studio_attach_job or studio_stop_job. FREE (CPU)."""
    return get_studio().list_my_jobs()


@_tool()
def studio_attach_job(job_id: str) -> dict[str, Any]:
    """Attach to the live scrubbed log + progress of YOUR running/finished job (e.g. started from the browser UI). Foreign actors' jobs are always denied. FREE (CPU)."""
    return get_studio().attach_job(job_id=job_id)


@_tool()
def studio_stop_job(job_id: str, confirm: bool = False) -> dict[str, Any]:
    """Stop YOUR running job's entire process group (SIGTERM -> 5s grace -> SIGKILL). Requires confirm=True. Never stops system/server processes. FREE (CPU)."""
    return get_studio().stop_job(job_id=job_id, confirm=confirm)


@_tool()
def studio_showcase_content(step: int = 0) -> dict[str, Any]:
    """Read public showcase tutorial step + guest limits from public_showcase_files/manifest.json. FREE (CPU)."""
    return get_studio().showcase_content(step=step)


# ------------------------------------------------------------ Lokale Worker-Mailbox (PRIVKEY bleibt lokal!)
@_tool()
def studio_propose_job(proposal: dict[str, Any]) -> dict[str, Any]:
    """OWNER-ONLY: stage a local-file-change proposal on the Space mailbox (max 1 MB, requires 'worker' id). Does NOT touch local files. The user reviews & signs it LOCALLY with their Ed25519 private key."""
    return get_studio().propose_job(proposal=proposal)


@_tool()
def studio_get_proposal(proposal_id: str) -> dict[str, Any]:
    """OWNER-ONLY: fetch full proposal record (for local diff preview & signing, or to check worker result/receipt)."""
    return get_studio().get_proposal(proposal_id=proposal_id)


@_tool()
def studio_submit_signed_envelope(proposal_id: str, envelope: dict[str, Any]) -> dict[str, Any]:
    """Submit an envelope {'job': {...}, 'signature': '<base64 Ed25519>'} that was signed LOCALLY by the user's approval tool after diff review. NEVER generate or ask for private keys on the Space."""
    return get_studio().submit_signed_envelope(proposal_id=proposal_id, envelope=envelope)


def run_stdio() -> None:
    for noisy in ("httpx", "httpcore", "huggingface_hub", "gradio_client", "mcp"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    if not (
        os.environ.get("AGENT_HF_TOKEN")
        or os.environ.get("HF_TOKEN")
        or os.environ.get("AGENT_OWNER_KEY")
        or os.environ.get("AGENT_APPROVER_PRIVKEY_PATH")
        or os.environ.get("AGENT_APPROVER_PRIVKEY_B64")
    ):
        # Auf stderr schreiben – stdout gehört im Stdio-Transport ausschließlich JSON-RPC!
        print(
            "[agent-workstation-mcp] Hinweis: Keine Auth konfiguriert (AGENT_HF_TOKEN / AGENT_OWNER_KEY / "
            "AGENT_APPROVER_PRIVKEY_PATH). Tools sind registriert; Showcase-Ansicht bleibt lesbar.",
            file=sys.stderr,
        )
    mcp.run(transport="stdio")


if __name__ == "__main__":
    run_stdio()
