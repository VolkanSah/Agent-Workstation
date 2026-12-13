"""Zentrales Runtime-Bootstrap: Einziger Ort, der `os.environ` liest (aufgerufen von app.py).

Warum diese Architektur (Design-Begründungen):
1. Einmaliger Env-Bootstrap -> `ServerConfig` (secret-frei, immutable) + `SecretBox` (nur RAM).
   Danach werden App-Secrets aus `os.environ` gelöscht, damit weder User-Skripte noch Libraries
   (`env`-Dumps, Tracebacks, Kindprozesse) Tokens mitlesen können. Gradio/HF-eigene Cookie-/OAuth-Secrets
   (`SPACE_SIGNING_SECRET`, `OAUTH_CLIENT_SECRET`) müssen für Gradio selbst im Hauptprozess bleiben,
   stehen aber im Scrubber und werden NIE an Kindprozesse weitergereicht.
2. Rollen werden bei JEDEM Aufruf frisch aus `gr.OAuthProfile` (HF-OIDC) bzw. signierten Headers abgeleitet,
   niemals aus `gr.State` oder Komponenten (jeder Gradio-Listener ist über `gradio_client` erreichbar,
   auch `api_name=False`!).
3. Owner-Identität nutzt primär die stabile OIDC-`sub` statt nur `preferred_username`
   (Schutz gegen Username-Umbenennung/Recycling).
4. Agent-Auth bevorzugt lokale Ed25519-Signaturen (Space hält nur Public Key -> kompromittierter Space
   kann kein Secret entwenden, das anderswo wiederverwendbar ist). `AGENT_OWNER_KEY` bleibt als optionaler,
   jederzeit rotierbarer Fallback für einfache Private-Setups erhalten.
5. Jeder Fehler in der Authentifizierung führt fail-closed zur Gast-/Visitor-Rolle. Verweigerte Zugriffe
   landen als `{ts, handler, role, reason}` im Audit – niemals mit Payloads, Prompts, IPs oder Tokens.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Callable, Mapping

# Wortgrenze bei AUTH, damit harmlose HF-Variablen wie SPACE_AUTHOR_NAME lesbar bleiben.
SENSITIVE_ENV_RE = re.compile(
    r"(TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|PRIVATE_?KEY|PRIVKEY|SIGNING|CREDENTIALS?|_AUTH\b|\bAUTH_|COOKIE|SESSION|OWNER_KEY|WORKER_TOKEN)",
    re.IGNORECASE,
)
GENERIC_SECRET_RES = (
    re.compile(r"hf_[A-Za-z0-9]{20,}"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"(?i)(X-Agent-(?:Owner-Key|Signature)[\"'\s:=]+)[^\s\"',}]+"),
)
DEBUG_MODES = ("false", "true", "dev")
LOCK = threading.RLock()

HF_RUNTIME_KEEP = {
    "SPACE_SIGNING_SECRET",
    "OAUTH_CLIENT_ID",
    "OAUTH_CLIENT_SECRET",
    "OAUTH_SCOPES",
    "OPENID_PROVIDER_URL",
    "SPACE_SESSION_TIMEOUT",
}

SIG_MAX_SKEW_S = 120  # signierte Agent-Requests sind max. 2 Minuten gültig
_NONCE_CACHE: dict[str, float] = {}
_AUDIT_BUFFER: list[dict[str, Any]] = []
_IDENTITY_PINNER: Callable[[str, str], str | None] | None = None


def _norm_tri(value: str | None, default: str = "false") -> str:
    v = str(value or "").strip().lower()
    if v in {"1", "yes", "on"}:
        return "true"
    if v in {"0", "no", "off"}:
        return "false"
    return v if v in DEBUG_MODES else default


def _env_flag(value: str | None, default: bool) -> bool:
    if value is None or str(value).strip() == "":
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class ServerConfig:
    debug_mode: str = "false"                # SPACE_DEBUG_MODE: false | true | dev (fail-closed)
    show_user_instances: bool = False        # SHOW_USER_INSTANCE_IN_UI (leer = folgt debug_mode)
    showcase_mode: str = "auto"              # SHOWCASE_MODE: auto | true | false
    guest_blender_demo: bool = True          # AGENT_GUEST_BLENDER_DEMO (nur im Showcase relevant)
    guest_anon_cpu_demo: bool = True         # AGENT_GUEST_ANON_CPU_DEMO (Mini-CPU ohne Login, 0 GPU)
    guest_can_execute: bool = False          # AGENT_GUEST_CAN_EXECUTE: NIEMALS implizit an – Shell/Modelle Owner-only!
    log_mode: str = "normal"                 # AGENT_LOG_MODE: off | normal | debug
    allow_gpu: bool = True                   # AGENT_ALLOW_GPU=0 -> harter Server-Kill-Switch
    require_gpu_confirm: bool | None = None  # AGENT_REQUIRE_GPU_CONFIRM
    max_gpu_duration: int = 120              # AGENT_MAX_GPU_DURATION (Sekunden)
    min_free_gb: float = 5.0                 # AGENT_MIN_FREE_GB
    force_thread_limits: bool = True         # AGENT_FORCE_THREAD_LIMITS
    gpu_size: str = "large"                  # AGENT_GPU_SIZE: large | xlarge
    blender_major: str = "4.5"               # AGENT_BLENDER_MAJOR
    blender_bin_override: str = ""           # BLENDER_BIN
    mount_path: str = "/data"                # AGENT_MOUNT_PATH (privater Bucket)
    mount_override: bool = False
    public_mount_path: str = "/public_files"  # AGENT_PUBLIC_MOUNT_PATH (dedizierter Public-Bucket)
    public_mount_override: bool = False
    public_bucket_override: str = ""         # AGENT_PUBLIC_BUCKET_ID / HF_PUBLIC_BUCKET_ID
    public_bucket_explicit: bool = False
    public_max_file_mb: int = 64             # AGENT_PUBLIC_MAX_FILE_MB (Schutz gegen versehentliche Riesen-Uploads)
    work_dir: str = "/tmp/agent_work"        # AGENT_WORK_DIR
    local_dir: str = "/tmp/agent_data"       # AGENT_LOCAL_DIR
    space_id: str = ""                       # HF_SPACE_ID / SPACE_ID
    space_author: str = ""                   # SPACE_AUTHOR_NAME
    space_repo_name: str = ""                # SPACE_REPO_NAME
    space_host: str = ""                     # SPACE_HOST
    space_disk_gb: int | None = None         # HF_SPACE_DISK_GB
    zerogpu: bool = False                    # SPACES_ZERO_GPU / HF_SPACE_FLAVOR
    space_flavor: str = ""
    owner_sub_override: str = ""             # AGENT_OWNER_SUB (optional hart gepinnte HF-OIDC sub)
    approver_pubkey_b64: str = ""            # AGENT_APPROVER_PUBKEY (öffentlicher Ed25519-Key – kein Secret!)
    dataset_override: str = ""               # AGENT_DATASET_REPO_OVERRIDE
    bucket_override: str = ""                # HF_BUCKET_ID
    bucket_explicit: bool = False
    retention_keep_last: int = 30            # AGENT_RETENTION_KEEP_LAST
    retention_max_age_hours: float = 24.0    # AGENT_RETENTION_MAX_AGE_HOURS
    startup_cuda_model: str = ""              # optional backend-only ZeroGPU emulation; off by default
    max_cached_models: int = 1               # AGENT_MAX_CACHED_MODELS
    # Harte Gast-Caps (warum: Showcase darf weder Owner-RAM/Disk noch Owner-GPU-Quota belasten)
    guest_anon_max_samples: int = 8
    guest_anon_max_px: int = 256
    guest_anon_cpu_s: int = 30
    guest_auth_max_samples: int = 32
    guest_auth_max_px: int = 512
    guest_auth_cpu_s: int = 90
    guest_auth_gpu_s: int = 20
    guest_max_script_bytes: int = 8192

    @property
    def is_dev(self) -> bool:
        return self.debug_mode == "dev"

    @property
    def showcase_active(self) -> bool:
        if self.showcase_mode == "true":
            return True
        if self.showcase_mode == "false":
            return False
        return self.debug_mode == "false"

    def as_public_dict(self) -> dict[str, Any]:
        return {
            "debug_mode": self.debug_mode,
            "show_user_instances": self.show_user_instances,
            "showcase_mode": self.showcase_mode,
            "showcase_active": self.showcase_active,
            "guest_blender_demo": self.guest_blender_demo,
            "guest_anon_cpu_demo": self.guest_anon_cpu_demo,
            "log_mode": self.log_mode,
            "allow_gpu": self.allow_gpu,
            "max_gpu_duration": self.max_gpu_duration,
            "min_free_gb": self.min_free_gb,
            "gpu_size": self.gpu_size,
            "blender_major": self.blender_major,
            "mount_path": self.mount_path,
            "public_mount_path": self.public_mount_path,
            "public_bucket_explicit": self.public_bucket_explicit,
            "public_max_file_mb": self.public_max_file_mb,
            "work_dir": self.work_dir,
            "space_id": self.space_id,
            "space_disk_gb": self.space_disk_gb,
            "zerogpu": self.zerogpu,
            "space_flavor": self.space_flavor,
            "max_cached_models": self.max_cached_models,
            "guest_can_execute": self.guest_can_execute,
            "ed25519_agent_auth": bool(self.approver_pubkey_b64),
            "owner_sub_pinned_via_env": bool(self.owner_sub_override),
        }


class SecretBox:
    """Hält Geheimnisse nur im RAM; `repr()` gibt niemals Werte aus. Liefert zentralen `scrub()`."""

    def __init__(self, values: Mapping[str, str] | None = None) -> None:
        object.__setattr__(self, "_values", dict(values or {}))
        pats = [re.compile(re.escape(v)) for v in self._values.values() if v and len(v) >= 6]
        object.__setattr__(self, "_literal_patterns", pats)

    def get(self, name: str, default: str | None = None) -> str | None:
        return self._values.get(name, default)

    @property
    def hf_token(self) -> str | None:
        return self._values.get("AGENT_HF_TOKEN") or self._values.get("HF_TOKEN") or None

    @property
    def owner_key(self) -> str | None:
        return self._values.get("AGENT_OWNER_KEY") or None

    @property
    def worker_token(self) -> str | None:
        return self._values.get("AGENT_WORKER_TOKEN") or None

    def verify_secret(self, name: str, candidate: str | None) -> bool:
        expected = self._values.get(name)
        if not expected or not candidate:
            return False
        try:
            return hmac.compare_digest(str(candidate).encode("utf-8"), expected.encode("utf-8"))
        except Exception:  # noqa: BLE001
            return False

    def verify_owner_key(self, candidate: str | None) -> bool:
        return self.verify_secret("AGENT_OWNER_KEY", candidate)

    def verify_worker_token(self, candidate: str | None) -> bool:
        return self.verify_secret("AGENT_WORKER_TOKEN", candidate)

    def scrub(self, text: Any) -> str:
        if text is None:
            return ""
        s = str(text)
        for pat in self._literal_patterns:
            s = pat.sub("<redacted>", s)
        s = GENERIC_SECRET_RES[0].sub("<redacted-hf-token>", s)
        s = GENERIC_SECRET_RES[1].sub("Bearer <redacted>", s)
        s = GENERIC_SECRET_RES[2].sub(r"\1<redacted>", s)
        return s

    def __repr__(self) -> str:
        return f"SecretBox(keys={sorted(self._values.keys())})"


class _ScrubFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        box = get_secrets()
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001
            msg = str(record.msg)
        record.msg = box.scrub(msg)
        record.args = ()
        return True


@dataclass(frozen=True)
class Actor:
    actor_id: str                 # "owner" | "hf:<sub_hash12>" | "anon:<sess_hash12>"
    role: str                     # "owner" | "guest" | "visitor"
    display_name: str             # nur eigener Username; für fremde Ansichten nie exposen!
    home_prefix: str
    can_execute: bool
    can_admin: bool
    can_view_instances: bool
    can_view_internals: bool
    can_demo_blender: bool = False
    is_hf_logged_in: bool = False
    session_id: str = ""
    auth_via: str = "none"        # "oauth-sub" | "ed25519" | "owner-key" | "hf-oauth-guest" | "none"

    @property
    def is_owner(self) -> bool:
        return self.role == "owner"

    @property
    def public_label(self) -> str:
        """Für fremde/geteilte Ansichten: niemals fremde HF-Usernamen ausgeben."""
        return "owner" if self.is_owner else ("hf-user" if self.is_hf_logged_in else "visitor")


VISITOR_ACTOR = Actor(
    actor_id="anon:boot",
    role="visitor",
    display_name="visitor",
    home_prefix="btmp/anon/boot",
    can_execute=False,
    can_admin=False,
    can_view_instances=False,
    can_view_internals=False,
    can_demo_blender=False,
    is_hf_logged_in=False,
    session_id="boot",
)


_CONFIG: ServerConfig = ServerConfig()
_SECRETS: SecretBox = SecretBox()
_LOGGERS_CONFIGURED = False


def register_identity_pinner(fn: Callable[[str, str], str | None] | None) -> None:
    """Storage registriert hier das Lesen/Pinnen von `bucket_rules/owner_identity.json` (kein Zirkelimport)."""
    global _IDENTITY_PINNER
    _IDENTITY_PINNER = fn


def bootstrap_from_env(env: Mapping[str, str] | None = None) -> ServerConfig:
    global _CONFIG, _SECRETS
    src: Mapping[str, str] = os.environ if env is None else env
    debug_mode = _norm_tri(src.get("SPACE_DEBUG_MODE"), "false")
    raw_show = (src.get("SHOW_USER_INSTANCE_IN_UI") or "").strip().lower()
    if raw_show == "dev":
        show_instances = True
    elif raw_show == "":
        show_instances = debug_mode in {"true", "dev"}
    else:
        show_instances = raw_show in {"1", "true", "yes", "on"}

    raw_showcase = (src.get("SHOWCASE_MODE") or "auto").strip().lower()
    showcase_mode = raw_showcase if raw_showcase in {"auto", "true", "false"} else "auto"
    log_override = (src.get("AGENT_LOG_MODE") or "").strip().lower()
    default_log = "debug" if debug_mode == "dev" else "normal"
    log_mode = log_override if log_override in {"off", "normal", "debug"} else default_log

    space_id = (src.get("HF_SPACE_ID") or src.get("SPACE_ID") or "").strip()
    author = (src.get("SPACE_AUTHOR_NAME") or "").strip()
    repo_name = (src.get("SPACE_REPO_NAME") or "").strip()
    if space_id and "/" in space_id:
        a, r = space_id.split("/", 1)
        author = author or a
        repo_name = repo_name or r
    elif author and repo_name:
        space_id = f"{author}/{repo_name}"

    flavor = (src.get("HF_SPACE_FLAVOR") or "").strip()
    zerogpu = src.get("SPACES_ZERO_GPU") == "1" or flavor.lower().startswith("zero")
    disk_raw = (src.get("HF_SPACE_DISK_GB") or "").strip()

    def _int(name: str, default: int, lo: int, hi: int) -> int:
        try:
            return max(lo, min(hi, int(src.get(name) or default)))
        except (TypeError, ValueError):
            return default

    try:
        min_free = max(1.0, float(src.get("AGENT_MIN_FREE_GB") or 5.0))
    except (TypeError, ValueError):
        min_free = 5.0
    try:
        max_age = max(0.5, float(src.get("AGENT_RETENTION_MAX_AGE_HOURS") or 24.0))
    except (TypeError, ValueError):
        max_age = 24.0

    req_raw = (src.get("AGENT_REQUIRE_GPU_CONFIRM") or "").strip().lower()
    req_confirm = True if req_raw in {"1", "true", "yes"} else (False if req_raw in {"0", "false", "no"} else None)
    mount_path = (src.get("AGENT_MOUNT_PATH") or "/data").strip() or "/data"
    public_mount_path = (src.get("AGENT_PUBLIC_MOUNT_PATH") or "/public_files").strip() or "/public_files"
    public_bucket_override = (src.get("AGENT_PUBLIC_BUCKET_ID") or src.get("HF_PUBLIC_BUCKET_ID") or "").strip()

    cfg = ServerConfig(
        debug_mode=debug_mode,
        show_user_instances=show_instances,
        showcase_mode=showcase_mode,
        guest_blender_demo=_env_flag(src.get("AGENT_GUEST_BLENDER_DEMO"), True),
        guest_anon_cpu_demo=_env_flag(src.get("AGENT_GUEST_ANON_CPU_DEMO"), True),
        guest_can_execute=_env_flag(src.get("AGENT_GUEST_CAN_EXECUTE"), False),
        log_mode=log_mode,
        allow_gpu=_env_flag(src.get("AGENT_ALLOW_GPU"), True),
        require_gpu_confirm=req_confirm,
        max_gpu_duration=_int("AGENT_MAX_GPU_DURATION", 120, 15, 1800),
        min_free_gb=min_free,
        force_thread_limits=_env_flag(src.get("AGENT_FORCE_THREAD_LIMITS"), True),
        gpu_size="xlarge" if (src.get("AGENT_GPU_SIZE") or "large").strip().lower() == "xlarge" else "large",
        blender_major=(src.get("AGENT_BLENDER_MAJOR") or "4.5").strip(),
        blender_bin_override=(src.get("BLENDER_BIN") or "").strip(),
        mount_path=mount_path,
        mount_override=bool((src.get("AGENT_MOUNT_PATH") or "").strip()),
        public_mount_path=public_mount_path,
        public_mount_override=bool((src.get("AGENT_PUBLIC_MOUNT_PATH") or "").strip()),
        public_bucket_override=public_bucket_override,
        public_bucket_explicit=bool(public_bucket_override),
        public_max_file_mb=_int("AGENT_PUBLIC_MAX_FILE_MB", 64, 1, 512),
        work_dir=(src.get("AGENT_WORK_DIR") or "/tmp/agent_work").strip(),
        local_dir=(src.get("AGENT_LOCAL_DIR") or "/tmp/agent_data").strip(),
        space_id=space_id,
        space_author=author,
        space_repo_name=repo_name,
        space_host=(src.get("SPACE_HOST") or "").strip(),
        space_disk_gb=int(disk_raw) if disk_raw.isdigit() else None,
        zerogpu=zerogpu,
        space_flavor=flavor or ("local-docker" if os.path.exists("/.dockerenv") else "local"),
        owner_sub_override=(src.get("AGENT_OWNER_SUB") or "").strip(),
        approver_pubkey_b64=(src.get("AGENT_APPROVER_PUBKEY") or "").strip(),
        dataset_override=(src.get("AGENT_DATASET_REPO_OVERRIDE") or "").strip(),
        bucket_override=(src.get("HF_BUCKET_ID") or "").strip(),
        bucket_explicit=bool((src.get("HF_BUCKET_ID") or "").strip()),
        retention_keep_last=_int("AGENT_RETENTION_KEEP_LAST", 30, 1, 500),
        retention_max_age_hours=max_age,
        startup_cuda_model=(src.get("AGENT_STARTUP_CUDA_MODEL") or "").strip()[:160],
        max_cached_models=_int("AGENT_MAX_CACHED_MODELS", 1, 1, 4),
        guest_anon_max_samples=_int("AGENT_GUEST_ANON_MAX_SAMPLES", 8, 1, 32),
        guest_anon_max_px=_int("AGENT_GUEST_ANON_MAX_PX", 256, 64, 512),
        guest_anon_cpu_s=_int("AGENT_GUEST_ANON_CPU_S", 30, 10, 90),
        guest_auth_max_samples=_int("AGENT_GUEST_AUTH_MAX_SAMPLES", 32, 1, 128),
        guest_auth_max_px=_int("AGENT_GUEST_AUTH_MAX_PX", 512, 64, 1024),
        guest_auth_cpu_s=_int("AGENT_GUEST_AUTH_CPU_S", 90, 10, 300),
        guest_auth_gpu_s=_int("AGENT_GUEST_AUTH_GPU_S", 20, 10, 60),
    )

    secret_values: dict[str, str] = {}
    for k, v in src.items():
        if v and SENSITIVE_ENV_RE.search(k):
            secret_values[k] = str(v)

    with LOCK:
        _SECRETS = SecretBox(secret_values)
        _CONFIG = cfg

    if env is None:
        purge_app_secrets_from_env()
        _configure_logging()
    return cfg


def purge_app_secrets_from_env() -> None:
    for k in list(os.environ.keys()):
        if k in HF_RUNTIME_KEEP:
            continue
        if SENSITIVE_ENV_RE.search(k):
            os.environ.pop(k, None)


def _configure_logging() -> None:
    global _LOGGERS_CONFIGURED
    root = logging.getLogger("agent_workstation")
    root.setLevel(logging.DEBUG if get_config().is_dev and get_config().log_mode == "debug" else logging.INFO)
    if not _LOGGERS_CONFIGURED:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        handler.addFilter(_ScrubFilter())
        root.addHandler(handler)
        root.propagate = False
        _LOGGERS_CONFIGURED = True


def get_logger(name: str = "app") -> logging.Logger:
    logger = logging.getLogger(f"agent_workstation.{name}")
    if get_config().log_mode == "off":
        logger.disabled = True
    return logger


def get_config() -> ServerConfig:
    return _CONFIG


def get_secrets() -> SecretBox:
    return _SECRETS


def scrub(text: Any) -> str:
    return _SECRETS.scrub(text)


# ---------------------------------------------------------------------------
# Lokale Ed25519-Verifikation für Agent->Space Requests (kein Privkey im Space!)
# ---------------------------------------------------------------------------
def canonical_json(obj: Any) -> bytes:
    """Einheitliche Kanonicalisierung für Signer (lokal) & Verifier (Space): allow_nan=False verhindert JSON-Divergenz."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("utf-8")


def agent_signing_payload(api_name: str, ts: int, nonce: str, body_sha256: str) -> bytes:
    return canonical_json(
        {
            "domain": "agent-workstation/space-api/v1",
            "actor": "owner",
            "api": api_name.lstrip("/"),
            "ts": int(ts),
            "nonce": str(nonce),
            "body_sha256": str(body_sha256),
        }
    )


def verify_ed25519_request(api_name: str, headers: Mapping[str, str], body_sha256: str = "") -> tuple[bool, str]:
    cfg = get_config()
    if not cfg.approver_pubkey_b64:
        return False, "no_pubkey"
    sig_b64 = headers.get("x-agent-signature", "")
    nonce = headers.get("x-agent-nonce", "")
    ts_raw = headers.get("x-agent-timestamp", "")
    if not (sig_b64 and nonce and ts_raw):
        return False, "missing_sig_headers"
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        ts = int(ts_raw)
        now = time.time()
        if abs(now - ts) > SIG_MAX_SKEW_S:
            return False, "sig_expired_or_skew"
        if len(nonce) < 16 or len(nonce) > 128:
            return False, "bad_nonce"
        with LOCK:
            for n, exp_ts in list(_NONCE_CACHE.items()):
                if exp_ts < now:
                    _NONCE_CACHE.pop(n, None)
            if nonce in _NONCE_CACHE:
                return False, "replay_nonce"
        claimed_body_hash = headers.get("x-agent-body-sha256", body_sha256)
        if body_sha256 and claimed_body_hash and not hmac.compare_digest(claimed_body_hash, body_sha256):
            return False, "body_hash_mismatch"
        pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(cfg.approver_pubkey_b64, validate=True))
        pub.verify(base64.b64decode(sig_b64, validate=True), agent_signing_payload(api_name, ts, nonce, claimed_body_hash))
        with LOCK:
            _NONCE_CACHE[nonce] = now + SIG_MAX_SKEW_S
        return True, "ok"
    except Exception as exc:  # noqa: BLE001 – jede ungültige Signatur/Encoding -> fail-closed
        return False, type(exc).__name__


# ---------------------------------------------------------------------------
# Zugriffs-Audit (bewusst OHNE Payloads, Prompts, IPs, Cookies oder Tokens!)
# ---------------------------------------------------------------------------
def audit_denied(handler: str, actor: Actor | None, reason: str) -> dict[str, Any]:
    entry = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "event": "access_denied",
        "handler": str(handler)[:64],
        "role": actor.role if actor else "unknown",
        "actor_hash": hashlib.sha256((actor.actor_id if actor else "none").encode()).hexdigest()[:12],
        "reason": str(reason)[:64],
    }
    with LOCK:
        _AUDIT_BUFFER.append(entry)
        if len(_AUDIT_BUFFER) > 500:
            del _AUDIT_BUFFER[: len(_AUDIT_BUFFER) - 500]
    return entry


def recent_audit() -> list[dict[str, Any]]:
    with LOCK:
        return list(_AUDIT_BUFFER[-100:])


# ---------------------------------------------------------------------------
# Rollenableitung pro Aufruf (fail-closed!)
# ---------------------------------------------------------------------------
def _request_headers(request: Any) -> dict[str, str]:
    if request is None:
        return {}
    headers = getattr(request, "headers", None) or {}
    try:
        return {str(k).lower(): str(v) for k, v in dict(headers).items()}
    except Exception:  # noqa: BLE001
        return {}


def _request_cookies(request: Any) -> dict[str, str]:
    if request is None:
        return {}
    cookies = getattr(request, "cookies", None) or {}
    try:
        return {str(k): str(v) for k, v in dict(cookies).items()}
    except Exception:  # noqa: BLE001
        return {}


def _visitor_actor(session_hash_src: Any) -> Actor:
    cfg = get_config()
    sess_id = hashlib.sha256(str(session_hash_src or "anon").encode("utf-8")).hexdigest()[:12]
    return Actor(
        actor_id=f"anon:{sess_id}",
        role="visitor",
        display_name="visitor",
        home_prefix=f"btmp/anon/{sess_id}",
        can_execute=cfg.guest_can_execute,
        can_admin=False,
        can_view_instances=False,
        can_view_internals=False,
        can_demo_blender=cfg.showcase_active and cfg.guest_blender_demo and cfg.guest_anon_cpu_demo,
        is_hf_logged_in=False,
        session_id=sess_id,
        auth_via="none",
    )


def resolve_actor(
    request: Any = None,
    profile: Any = None,
    explicit_owner_key: str | None = None,
    api_name: str = "",
    body_sha256: str = "",
) -> Actor:
    """Leitet die Rolle bei JEDEM Aufruf frisch ab. Jede Exception -> Visitor (fail-closed)."""
    cfg = get_config()
    try:
        headers = _request_headers(request)
        cookies = _request_cookies(request)
        session_hash_src = getattr(request, "session_hash", None) or headers.get("x-forwarded-for") or "anon"

        # 1) Lokale Ed25519-Signatur (bevorzugt: Space hält nur Public Key)
        if api_name and headers.get("x-agent-signature"):
            ok_sig, _why = verify_ed25519_request(api_name, headers, body_sha256=body_sha256)
            if ok_sig:
                sess_id = hashlib.sha256(str(session_hash_src).encode()).hexdigest()[:12]
                return Actor(
                    actor_id="owner", role="owner", display_name=cfg.space_author or "owner",
                    home_prefix="home/owner", can_execute=True, can_admin=True,
                    can_view_instances=cfg.show_user_instances, can_view_internals=cfg.debug_mode in {"true", "dev"},
                    can_demo_blender=True, is_hf_logged_in=False, session_id=sess_id, auth_via="ed25519",
                )

        # 2) HF-OAuth Profil (OIDC sub + preferred_username) – request.username wird NICHT verwendet!
        if profile is not None:
            sub = str(profile.get("sub") or "").strip()
            username = str(profile.get("preferred_username") or getattr(profile, "username", "") or "").strip()
            if sub and username:
                pinned_sub = cfg.owner_sub_override
                if not pinned_sub and _IDENTITY_PINNER is not None:
                    # Liest existierenden Pin bzw. pinnt beim ersten Login des SPACE_AUTHOR_NAME
                    pinned_sub = _IDENTITY_PINNER(sub if username == cfg.space_author else "", sub) or ""
                is_oauth_owner = bool(pinned_sub and hmac.compare_digest(sub, pinned_sub))
                if not pinned_sub and cfg.space_author and hmac.compare_digest(username, cfg.space_author):
                    # Kein Storage-Mount verfügbar -> Fallback nur exakter Username-Match
                    is_oauth_owner = True
                sess_id = hashlib.sha256(f"hf:{sub}".encode()).hexdigest()[:12]
                if is_oauth_owner:
                    return Actor(
                        actor_id="owner", role="owner", display_name=username,
                        home_prefix="home/owner", can_execute=True, can_admin=True,
                        can_view_instances=cfg.show_user_instances, can_view_internals=cfg.debug_mode in {"true", "dev"},
                        can_demo_blender=True, is_hf_logged_in=True, session_id=sess_id, auth_via="oauth-sub",
                    )
                sub_hash = hashlib.sha256(sub.encode()).hexdigest()[:12]
                return Actor(
                    actor_id=f"hf:{sub_hash}", role="guest", display_name=username,
                    home_prefix=f"home/users/{sub_hash}",
                    can_execute=cfg.guest_can_execute, can_admin=False,
                    can_view_instances=False, can_view_internals=False,
                    can_demo_blender=cfg.showcase_active and cfg.guest_blender_demo,
                    is_hf_logged_in=True, session_id=sess_id, auth_via="hf-oauth-guest",
                )

        # 3) Optionaler rotierbarer Owner-Key (Fallback für einfache Private-Setups)
        auth_hdr = headers.get("authorization", "")
        owner_bearer = auth_hdr[6:].strip() if auth_hdr.lower().startswith("owner ") else None
        candidate = explicit_owner_key or headers.get("x-agent-owner-key") or owner_bearer
        if candidate and get_secrets().verify_owner_key(candidate):
            sess_id = hashlib.sha256(str(session_hash_src).encode()).hexdigest()[:12]
            return Actor(
                actor_id="owner", role="owner", display_name=cfg.space_author or "owner",
                home_prefix="home/owner", can_execute=True, can_admin=True,
                can_view_instances=cfg.show_user_instances, can_view_internals=cfg.debug_mode in {"true", "dev"},
                can_demo_blender=True, is_hf_logged_in=False, session_id=sess_id, auth_via="owner-key",
            )

        return _visitor_actor(session_hash_src)
    except Exception:  # noqa: BLE001 – niemals durch Auth-Fehler in höhere Rechte rutschen
        return VISITOR_ACTOR


def public_dict_snapshot() -> Mapping[str, Any]:
    return MappingProxyType(get_config().as_public_dict())
