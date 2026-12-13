"""Universeller Agent-Client (Python SDK + CLI) für private HF Gradio Agent-Workstation-Spaces.

Vendor-neutral über offene Standards (`gradio_client` + MCP): für Coding-Agents, MCP-Clients,
Web-Agents mit Sandbox/Terminal und eigene Automatisierungen. Bewusst OHNE proprietäre LLM-Vendor-SDKs
und ohne OpenAI-Support.

Eigenschaften / Features:
- Kapselt alle 34 öffentlichen `api_name`s mit Keyword-Argumenten (stabil gegenüber DE/EN UI-Sprache).
- Normalisiert Gradio-6-Rückgaben: Dataframe-Dicts -> Listen/Dicts, Datei-/Gallery-Objekte -> lokale Pfade,
  `Exit: N`-Logs -> `exit_code`, `[FEHLER / ERROR]`-Texte -> `ok=False`.
- Prüft UI-Slider-Grenzen (Auflösung, Steps, Samples, Timeout, Limit) lokal VOR dem Request.
- **Lokaler Kostenschutz VOR dem Netzwerk-Call:** GPU-Methoden verlangen `session_unlock=True` UND
  `confirm_gpu=True`. Mit `AGENT_CLIENT_ALLOW_GPU=0` ist GPU clientseitig hart gesperrt.
- Lazy Connection: Der Gradio-Client verbindet sich erst beim ersten tatsächlichen Call.

Konfiguration / Configuration:
  export AGENT_HF_TOKEN="<INPUT_HF_TOKEN>"
  export AGENT_SPACE_ID="<INPUT_SPACE_ID>"   # '<owner>/<space>' oder 'https://huggingface.co/spaces/<owner>/<space>'

CLI-Beispiele / CLI examples:
  python3 agent_client.py health --json
  python3 agent_client.py top
  python3 agent_client.py cpu "python3 --version && nproc" --json
  python3 agent_client.py blender --samples 32 --json                 # reine CPU (0 GPU-Kosten)
  python3 agent_client.py kill <PID> --confirm
  python3 agent_client.py preload stabilityai/sdxl-turbo              # CPU-Preload (0 GPU-Kosten)
  python3 agent_client.py image "brass pocket watch" --confirm-gpu    # NUR nach expliziter User-Freigabe!
  python3 agent_client.py mcp                                         # startet MCP-Stdio-Server
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import inspect
import json
import os
import re
import secrets
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from gradio_client import Client, handle_file

try:
    from gradio_client.exceptions import AppError
except ImportError:  # sehr alte gradio_client-Versionen
    AppError = ()  # type: ignore[assignment,misc]

DEFAULT_SPACE = ""  # Open-Source: bewusst kein persönlicher Default – via AGENT_SPACE_ID / --space setzen!
DEFAULT_MODEL = "stabilityai/sdxl-turbo"

PROCESS_COLUMNS = [
    "pid", "category", "name", "cpu_pct", "pss_mib", "threads", "status", "age", "actor", "job_id", "protected", "cmdline",
]
LEGACY_PROCESS_COLUMNS = [
    "pid", "name", "cpu_pct", "rss_mib", "threads", "status", "age", "job_id", "protected", "cmdline",
]
FILE_COLUMNS = ["path", "size", "source"]  # exakt store.list_outputs() / i18n col_path, col_size, col_source
JOB_COLUMNS = ["ts", "kind", "status", "details"]

# Spiegel von storage.DEFAULT_CONFIG (nur Fallback, falls /reload_settings nicht erreichbar ist).
DEFAULT_SETTINGS: dict[str, Any] = {
    "image_model": "black-forest-labs/FLUX.1-schnell",
    "image_steps": 4,
    "image_guidance": 0.0,
    "image_width": 1024,
    "image_height": 1024,
    "language": "auto",
    "blender_samples": 64,
    "blender_device": "CPU",
    "blender_resolution_pct": 100,
    "auto_upload_outputs": True,
    "bucket_prefix": "home/owner",
}

# Exakt die 11 Parameter von /save_settings & /export_backup (favorite_models bleibt clientseitig bekannt, wird nicht als 12. Input geschickt).
SAVE_SETTING_KEYS = [
    "image_model", "image_steps", "image_guidance", "image_width", "image_height", "language",
    "blender_samples", "blender_device", "blender_resolution_pct", "auto_upload_outputs", "bucket_prefix",
]

PUBLIC_ROOT = "public_showcase_files"


def canonical_json(obj: Any) -> bytes:
    """Muss exakt `runtime_config.canonical_json` entsprechen (Signer lokal = Verifier im Space)."""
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

# Exakte UI-Slider-Grenzen aus app.py (Gradio validiert Inputs serverseitig gegen diese Komponenten!).
PARAM_RANGES: dict[str, tuple[float, float, float | None]] = {
    "limit": (5, 100, 1),
    "width": (256, 2048, 64),
    "height": (256, 2048, 64),
    "image_width": (256, 2048, 64),
    "image_height": (256, 2048, 64),
    "steps": (1, 50, 1),
    "image_steps": (1, 50, 1),
    "guidance": (0.0, 15.0, 0.5),
    "image_guidance": (0.0, 15.0, 0.5),
    "samples": (1, 2048, 1),
    "blender_samples": (1, 2048, 1),
    "resolution_pct": (10, 200, 10),
    "blender_resolution_pct": (10, 200, 10),
    "timeout": (10, 600, 10),
    "keep_last": (1, 200, 1),
}

# Kompakte, add-on-freie Standardszene (läuft unter Blender --factory-startup auf CPU).
DEFAULT_CPU_SCENE = """import bpy, math
bpy.ops.object.select_all(action="SELECT")
bpy.ops.object.delete(use_global=False)
bpy.ops.mesh.primitive_plane_add(size=20, location=(0, 0, 0))
bpy.ops.mesh.primitive_monkey_add(location=(0, 0, 1.0))
monkey = bpy.context.active_object
bpy.ops.object.shade_smooth()
mat = bpy.data.materials.new("Gold"); mat.use_nodes = True
bsdf = mat.node_tree.nodes["Principled BSDF"]
bsdf.inputs["Base Color"].default_value = (0.85, 0.55, 0.2, 1)
bsdf.inputs["Metallic"].default_value = 1.0
bsdf.inputs["Roughness"].default_value = 0.2
monkey.data.materials.append(mat)
bpy.ops.object.camera_add(location=(3.5, -3.5, 2.4))
cam = bpy.context.active_object
cam.rotation_euler = (-cam.location).to_track_quat("-Z", "Y").to_euler()
bpy.context.scene.camera = cam
bpy.ops.object.light_add(type="AREA", location=(3, -2, 4))
key = bpy.context.active_object; key.data.energy = 900; key.data.size = 3.0
key.rotation_euler = (-key.location).to_track_quat("-Z", "Y").to_euler()
bpy.context.scene.render.resolution_x = 512
bpy.context.scene.render.resolution_y = 512
"""

_ERROR_PREFIXES = ("[FEHLER", "[ERROR", "[GESPERRT", "[LOCKED", "[BLOCKED", "[GESCHÜTZT", "[PROTECTED", "[ABGELEHNT", "[DENIED", "[SHOWCASE", "[FILTER")
_EXIT_RE = re.compile(r"\bExit:\s*(-?\d+)")
_DURATION_RE = re.compile(r"\bDuration:\s*([0-9.]+)s")
_GPU_RE = re.compile(r"\bRequested GPU:\s*([0-9.]+)s")
_URI_RE = re.compile(r"hf://buckets/[^\s\"']+")
_DEVICE_RE = re.compile(r"\bDevice:\s*([^\s·]+)")
_THREADS_RE = re.compile(r"\bThreads:\s*(\d+)")


class StudioClientError(RuntimeError):
    """Basisfehler des lokalen Agent-Clients (vor oder während eines Space-Calls)."""


class GPUApprovalRequired(StudioClientError):
    """Wird lokal geworfen, BEVOR ein kostenpflichtiger GPU-Call das Gerät verlässt."""


def normalize_space_id(raw: str) -> str:
    """Akzeptiert '<owner>/<space>' oder 'https://huggingface.co/spaces/<owner>/<space>' (auch mit /tree/...)."""
    s = (raw or "").strip().rstrip("/")
    m = re.match(r"^https?://huggingface\.co/spaces/([^/\s]+)/([^/\s?#]+)", s)
    if m:
        return f"{m.group(1)}/{m.group(2)}"
    return s


def validate_param(name: str, value: Any) -> None:
    """Lokale Vorprüfung gegen die UI-Slider-Grenzen – verhindert serverseitige Gradio-AppErrors."""
    if name not in PARAM_RANGES or value is None:
        return
    lo, hi, step = PARAM_RANGES[name]
    v = float(value)
    if not (lo <= v <= hi):
        raise StudioClientError(
            f"Parameter '{name}={value}' außerhalb des erlaubten Bereichs [{lo:g}, {hi:g}]"
            + (f" (Schrittweite {step:g})." if step else ".")
        )
    if step and step > 1 and abs(((v - lo) / step) - round((v - lo) / step)) > 1e-6:
        raise StudioClientError(
            f"Parameter '{name}={value}' entspricht nicht der Schrittweite {step:g} ab {lo:g} "
            f"(z. B. {int(lo)}, {int(lo + step)}, ...)."
        )


def _truthy_env(name: str, default: str = "0") -> bool:
    return os.environ.get(name, default).strip().lower() not in ("0", "false", "no", "off", "")


def require_gpu_approval(session_unlock: bool, confirm_gpu: bool) -> None:
    """Lokaler Double-Lock: blockiert GPU-Calls bereits im Client (0 Netzwerk, 0 GPU-Sekunden)."""
    if not _truthy_env("AGENT_CLIENT_ALLOW_GPU", "1"):
        raise GPUApprovalRequired(
            "GPU ist clientseitig hart gesperrt (AGENT_CLIENT_ALLOW_GPU=0). / GPU hard-disabled on client."
        )
    if not (session_unlock and confirm_gpu):
        raise GPUApprovalRequired(
            "GPU-Call lokal blockiert: Es sind sowohl session_unlock=True als auch confirm_gpu=True nötig – "
            "und nur NACH ausdrücklicher Freigabe durch den User für genau diesen Call. "
            "Nutze stattdessen CPU (0 GPU-Kosten)."
        )


def unwrap_file(value: Any) -> str | None:
    """Extrahiert einen lokalen Dateipfad aus Gradio-6-File/Image/Gallery-Rückgaben."""
    if value is None:
        return None
    if isinstance(value, (str, Path)):
        return str(value)
    if isinstance(value, dict):
        for key in ("path", "url", "name", "image", "video", "file"):
            if key in value and value[key] is not None:
                got = unwrap_file(value[key])
                if got:
                    return got
        return None
    if isinstance(value, (list, tuple)) and value:
        return unwrap_file(value[0])
    return str(value)


def unwrap_files(value: Any) -> list[str]:
    """Extrahiert alle lokalen Pfade aus einer Gradio-Gallery/Dateiliste."""
    if not value:
        return []
    items = value if isinstance(value, (list, tuple)) else [value]
    out: list[str] = []
    for item in items:
        p = unwrap_file(item)
        if p:
            out.append(p)
    return out


def unwrap_table(value: Any) -> tuple[list[str], list[list[Any]]]:
    """Packt Gradio-6-Dataframe-Rückgaben (`{"headers": [...], "data": [[...]]}`) und nackte Listen aus."""
    if isinstance(value, dict) and "data" in value:
        headers = [str(h) for h in (value.get("headers") or [])]
        rows = [list(r) if isinstance(r, (list, tuple)) else [r] for r in (value.get("data") or [])]
        return headers, rows
    if isinstance(value, list):
        return [], [list(r) if isinstance(r, (list, tuple)) else [r] for r in value]
    return [], []


def rows_to_dicts(rows: list[list[Any]], columns: list[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in rows:
        d: dict[str, Any] = {}
        for i, col in enumerate(columns):
            val: Any = row[i] if i < len(row) else None
            if col == "details" and isinstance(val, str):
                try:
                    val = json.loads(val)
                except (ValueError, TypeError):
                    pass
            if col == "protected" and isinstance(val, str):
                val = val.strip().lower() in ("ja", "yes", "true", "1")
            d[col] = val
        if len(row) > len(columns):
            d["extra"] = list(row[len(columns):])
        out.append(d)
    return out


def status_ok(message: Any) -> bool:
    if not isinstance(message, str):
        return True
    head = message.lstrip().upper()
    return not head.startswith(tuple(p.upper() for p in _ERROR_PREFIXES))


def _rx(pattern: re.Pattern[str], text: str, cast: Any = str) -> Any:
    m = pattern.search(text or "")
    return cast(m.group(1)) if m else None


def _update_value(item: Any) -> Any:
    """Liest den Wert aus einem Gradio `gr.update(value=...)`-Objekt (dict oder ComponentUpdate)."""
    if isinstance(item, dict):
        return item.get("value", item)
    if hasattr(item, "value"):
        return getattr(item, "value")
    return item


_TRACE_ITEM_RE = re.compile(r"<li><code>(.*?)</code>\s*[–-]\s*(.*?)</li>", re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_HEAP_RE = re.compile(r"Heap:\s*([0-9.]+)\s*[→>-]+\s*([0-9.]+)\s*GiB")


def parse_trace_html(html_text: Any) -> list[dict[str, str]]:
    """Wandelt den Workaround-Trace (`<li><code>code</code> – text</li>`) zurück in strukturierte Dicts."""
    if not isinstance(html_text, str) or "<li>" not in html_text:
        return []
    import html as _html

    return [
        {"code": _html.unescape(m.group(1)).strip(), "text": _html.unescape(_TAG_RE.sub("", m.group(2))).strip()}
        for m in _TRACE_ITEM_RE.finditer(html_text)
    ]


def _json_safe(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items() if not str(k).startswith("_")}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(x) for x in obj]
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        return obj
    return repr(obj)[:200]


def uri_to_remote_path(uri: str | None) -> str | None:
    """'hf://buckets/<owner>/<bucket>/<path>' -> '<path>'."""
    if not uri:
        return None
    if uri.startswith("hf://buckets/"):
        parts = uri[len("hf://buckets/"):].split("/", 2)
        return parts[2] if len(parts) == 3 else None
    return uri


def process_dicts(rows: list[list[Any]]) -> list[dict[str, Any]]:
    """Unterstützt sowohl das neue 12-Spalten-Layout (mit Kategorie/PSS/Actor) als auch ältere 10-Spalten-Server."""
    if rows and len(rows[0]) >= 12:
        return rows_to_dicts(rows, PROCESS_COLUMNS)
    legacy = rows_to_dicts(rows, LEGACY_PROCESS_COLUMNS)
    for d in legacy:
        d.setdefault("pss_mib", d.get("rss_mib"))
        d.setdefault("category", "tools" if d.get("job_id") not in (None, "", "—") else "app")
        d.setdefault("actor", "owner")
    return legacy


class StudioClient:
    """Universeller Client für alle 34 öffentlichen Agent-Workstation-Endpunkte.

    Die Verbindung wird **lazy** beim ersten Call aufgebaut (MCP-Server können dadurch sofort starten).
    """

    def __init__(
        self,
        space_id: str | None = None,
        token: str | None = None,
        lang: str | None = None,
        download_dir: str | Path | None = None,
        owner_key: str | None = None,
    ) -> None:
        raw_space = (
            space_id
            or os.environ.get("AGENT_SPACE_ID")
            or os.environ.get("SPACE_ID")
            or os.environ.get("HF_SPACE_ID")
            or DEFAULT_SPACE
        )
        self.space_id = normalize_space_id(raw_space)
        # Token & Owner-Key werden niemals geloggt oder in Ergebnissen zurückgegeben.
        self._token = token or os.environ.get("AGENT_HF_TOKEN") or os.environ.get("HF_TOKEN")
        self._owner_key = owner_key or os.environ.get("AGENT_OWNER_KEY") or None
        # Optionaler LOKALER Ed25519-Privkey (NIEMALS an den Space senden – nur die Signatur geht raus!).
        # Warum: Der Space hält nur AGENT_APPROVER_PUBKEY; selbst ein kompromittierter Space kann keinen Privkey stehlen.
        self._ed_key: Any = None
        priv_path = os.environ.get("AGENT_APPROVER_PRIVKEY_PATH") or ""
        priv_b64 = os.environ.get("AGENT_APPROVER_PRIVKEY_B64") or ""
        if priv_path or priv_b64:
            try:
                from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

                raw_priv = (
                    Path(priv_path).expanduser().read_bytes()[:32]
                    if priv_path
                    else base64.b64decode(priv_b64, validate=True)
                )
                if len(raw_priv) != 32:
                    raise ValueError("Ed25519 Seed muss exakt 32 Bytes sein.")
                self._ed_key = Ed25519PrivateKey.from_private_bytes(raw_priv)
            except Exception as exc:
                raise StudioClientError(f"Lokaler Ed25519-Privkey konnte nicht geladen werden: {type(exc).__name__}") from exc
        self.lang = (lang or os.environ.get("AGENT_LANG") or "de").lower()[:2]
        if self.lang not in ("de", "en"):
            self.lang = "de"
        self.download_dir = Path(
            download_dir or os.environ.get("AGENT_DOWNLOAD_DIR") or "./studio_downloads"
        ).expanduser()
        self._client: Client | None = None

    @property
    def client(self) -> Client:
        if not self.space_id:
            raise StudioClientError(
                "Keine Space-ID konfiguriert / No Space ID configured: setze AGENT_SPACE_ID=<INPUT_SPACE_ID> "
                "('<owner>/<space>' oder 'https://huggingface.co/spaces/<owner>/<space>') "
                "oder übergib --space <INPUT_SPACE_ID>."
            )
        if self._client is None:
            headers = {"X-Agent-Owner-Key": self._owner_key} if self._owner_key else None
            try:
                self._client = Client(self.space_id, token=self._token, headers=headers, verbose=False)  # gradio_client >= 2.x
            except TypeError:
                try:
                    self._client = Client(self.space_id, hf_token=self._token, headers=headers, verbose=False)  # gradio_client 1.x
                except Exception as exc:
                    raise StudioClientError(f"Verbindung zu Space '{self.space_id}' fehlgeschlagen: {exc}") from exc
            except Exception as exc:
                raise StudioClientError(f"Verbindung zu Space '{self.space_id}' fehlgeschlagen: {exc}") from exc
        return self._client

    def __repr__(self) -> str:  # niemals Token/Owner-Key in repr!
        return (
            f"StudioClient(space_id={self.space_id!r}, lang={self.lang!r}, "
            f"has_token={bool(self._token)}, has_owner_key={bool(self._owner_key)})"
        )

    # ------------------------------------------------------------------ intern
    def _predict(self, api_name: str, **kwargs: Any) -> Any:
        for k in ("limit", "width", "height", "steps", "guidance", "samples", "resolution_pct", "timeout", "keep_last"):
            if k in kwargs:
                validate_param(k, kwargs[k])
        req_headers: dict[str, str] | None = None
        if self._ed_key is not None:
            ts = int(time.time())
            nonce = secrets.token_urlsafe(18)
            body_sha = hashlib.sha256(canonical_json(_json_safe(kwargs))).hexdigest()
            sig = self._ed_key.sign(agent_signing_payload(api_name, ts, nonce, body_sha))
            req_headers = {
                "X-Agent-Timestamp": str(ts),
                "X-Agent-Nonce": nonce,
                "X-Agent-Body-Sha256": body_sha,
                "X-Agent-Signature": base64.b64encode(sig).decode("ascii"),
            }
        hdr_kw = {"headers": req_headers} if req_headers else {}
        try:
            return self.client.predict(api_name=api_name, **hdr_kw, **kwargs)
        except StudioClientError:
            raise
        except TypeError as exc:
            # Übergangs-Kompatibilität: ältere Space-Revisions ohne PR-#5-Trailing-Kwargs nicht hart brechen,
            # sofern die neuen Optionen auf ihren Defaults stehen.
            m_unknown = re.search(r"Parameter `(\w+)` is not a valid key-word argument", str(exc))
            _OPT_V5 = {"collect_metrics", "category", "loras_json", "filter_name", "family_hint", "num_frames"}
            if m_unknown and m_unknown.group(1) in _OPT_V5:
                key = m_unknown.group(1)
                non_default = (
                    (key == "collect_metrics" and bool(kwargs.get(key)))
                    or (key == "category" and kwargs.get(key) not in (None, "", "all"))
                    or (key in {"loras_json", "family_hint"} and bool(kwargs.get(key)))
                    or (key == "filter_name" and kwargs.get(key) not in (None, "", "default"))
                    or (key == "num_frames" and int(kwargs.get(key) or 1) != 1)
                )
                if non_default:
                    raise StudioClientError(
                        f"Der laufende Space kennt `{key}` noch nicht (ältere Revision vor PR #5) – bitte erst PR mergen/neu starten."
                    ) from exc
                compat = {k: v for k, v in kwargs.items() if k not in _OPT_V5}
                try:
                    if req_headers and self._ed_key is not None:
                        body_sha = hashlib.sha256(canonical_json(_json_safe(compat))).hexdigest()
                        ts = int(time.time())
                        nonce = secrets.token_urlsafe(18)
                        req_headers = {
                            "X-Agent-Timestamp": str(ts), "X-Agent-Nonce": nonce,
                            "X-Agent-Body-Sha256": body_sha,
                            "X-Agent-Signature": base64.b64encode(
                                self._ed_key.sign(agent_signing_payload(api_name, ts, nonce, body_sha))
                            ).decode("ascii"),
                        }
                    return self.client.predict(api_name=api_name, **({"headers": req_headers} if req_headers else {}), **compat)
                except Exception as exc2:
                    exc = exc2
            if AppError and isinstance(exc, AppError):
                raise StudioClientError(f"Space {api_name} lehnte Eingabe ab: {exc}") from exc
            raise StudioClientError(f"Fehler bei {api_name}: {type(exc).__name__}: {exc}") from exc
        except Exception as exc:
            if AppError and isinstance(exc, AppError):
                raise StudioClientError(f"Space {api_name} lehnte Eingabe ab: {exc}") from exc
            raise StudioClientError(f"Fehler bei {api_name}: {type(exc).__name__}: {exc}") from exc

    @staticmethod
    def _upload(value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, (str, Path)):
            p = Path(value).expanduser()
            if not p.exists():
                raise StudioClientError(f"Lokale Datei nicht gefunden / Local file not found: {p}")
            return handle_file(str(p))
        return value  # bereits handle_file(...)-Objekt oder URL-Dict

    def _save_copy(self, local_path: str | None, dest: str | Path | None = None) -> str | None:
        """Kopiert eine vom Gradio-Client geladene Temp-Datei an einen stabilen Zielort."""
        if not local_path:
            return None
        if dest is not None:
            target = Path(dest).expanduser()
            if target.is_dir() or str(dest).endswith(("/", os.sep)):
                target = target / Path(local_path).name
        else:
            self.download_dir.mkdir(parents=True, exist_ok=True)
            target = self.download_dir / Path(local_path).name
        target.parent.mkdir(parents=True, exist_ok=True)
        src_p = Path(local_path)
        if src_p.exists() and src_p.resolve() != target.resolve():
            shutil.copy2(src_p, target)
            return str(target)
        return str(target if target.exists() else local_path)

    def _settings_payload(self, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
        unknown = set(overrides or {}) - set(SAVE_SETTING_KEYS)
        if unknown:
            raise StudioClientError(f"Unbekannte Settings-Keys / Unknown setting keys: {sorted(unknown)}")
        for k, v in (overrides or {}).items():
            validate_param(k, v)
        try:
            current = self.reload_settings()["settings"]
        except StudioClientError:
            current = {}
        payload = {k: current.get(k, DEFAULT_SETTINGS[k]) for k in SAVE_SETTING_KEYS}
        payload.update(overrides or {})
        return payload

    # --------------------------------------------------------------- System / TM
    def view_api(self) -> Any:
        if "print_info" in inspect.signature(self.client.view_api).parameters:
            return self.client.view_api(print_info=False)
        return self.client.view_api()

    def health(self, session_unlock: bool = False) -> dict[str, Any]:
        res = self._predict("/health", session_unlock=session_unlock, lang=self.lang)
        info = res[0] if isinstance(res, (tuple, list)) else res
        return dict(info)

    def top(
        self, only_workloads: bool = False, sort_by: str = "category", limit: int = 40, category: str = "all"
    ) -> dict[str, Any]:
        snap = self._predict(
            "/tm_snapshot", lang=self.lang, only_workloads=only_workloads, sort_by=sort_by, limit=int(limit), category=category
        )
        if not isinstance(snap, dict):
            raise StudioClientError(f"Unerwartetes /tm_snapshot-Format: {type(snap).__name__}")
        out = dict(snap)
        _, rows = unwrap_table(snap.get("processes", []))
        out["process_rows"] = rows
        out["processes"] = process_dicts(rows)
        return out

    def list_processes(
        self, only_workloads: bool = False, sort_by: str = "category", limit: int = 40, category: str = "all"
    ) -> list[dict[str, Any]]:
        res = self._predict(
            "/list_processes", only_workloads=only_workloads, sort_by=sort_by, limit=int(limit), lang=self.lang, category=category
        )
        data = res[0] if isinstance(res, (tuple, list)) and len(res) == 1 else res
        _, rows = unwrap_table(data)
        return process_dicts(rows)

    def kill_process(
        self, pid: int, signal_name: str = "SIGTERM", confirm: bool = False, session_unlock: bool = False, category: str = "all"
    ) -> dict[str, Any]:
        if not confirm:
            raise StudioClientError("Kill abgebrochen: confirm=True ist lokal zwingend erforderlich.")
        sig = str(signal_name).upper()
        if sig not in ("SIGTERM", "SIGKILL"):
            raise StudioClientError("signal_name muss 'SIGTERM' oder 'SIGKILL' sein.")
        msg, _, table = self._predict(
            "/kill_process",
            pid=int(pid), signal_name=sig, confirm_kill=True, only_workloads=False,
            sort_by="category", session_unlock=session_unlock, lang=self.lang, category=category,
        )
        _, rows = unwrap_table(table)
        return {"ok": status_ok(msg), "message": msg, "processes": process_dicts(rows)}

    # -------------------------------------------------------------- Live-Jobs & dynamische Modelle
    def list_my_jobs(self) -> list[dict[str, Any]]:
        res = self._predict("/list_my_jobs")
        return res[0] if isinstance(res, (tuple, list)) and len(res) == 1 and isinstance(res[0], list) else (res or [])

    def attach_job(self, job_id: str) -> dict[str, Any]:
        res = self._predict("/attach_job", job_id=job_id)
        return dict(res[0] if isinstance(res, (tuple, list)) else res)

    def stop_job(self, job_id: str, confirm: bool = False) -> dict[str, Any]:
        if not confirm:
            raise StudioClientError("Stop abgebrochen: confirm=True ist lokal erforderlich.")
        res = self._predict("/stop_job", job_id=job_id, confirm=True)
        return dict(res[0] if isinstance(res, (tuple, list)) else res)

    def inspect_model(self, model_id: str, family_hint: str = "") -> dict[str, Any]:
        res = self._predict("/inspect_model", model_id=model_id, family_hint=family_hint or "")
        return dict(res[0] if isinstance(res, (tuple, list)) else res)

    def showcase_content(self, step: int = 0) -> dict[str, Any]:
        res = self._predict("/showcase_content", step=int(step), lang=self.lang)
        return dict(res[0] if isinstance(res, (tuple, list)) else res)

    def propose_job(self, proposal: dict[str, Any]) -> dict[str, Any]:
        res = self._predict("/propose_job", proposal_json=canonical_json(proposal).decode("utf-8"))
        return dict(res[0] if isinstance(res, (tuple, list)) else res)

    def get_proposal(self, proposal_id: str) -> dict[str, Any]:
        res = self._predict("/get_proposal", proposal_id=proposal_id)
        return dict(res[0] if isinstance(res, (tuple, list)) else res)

    def submit_signed_envelope(self, proposal_id: str, envelope: dict[str, Any]) -> dict[str, Any]:
        res = self._predict(
            "/submit_signed_envelope", proposal_id=proposal_id, envelope_json=canonical_json(envelope).decode("utf-8")
        )
        return dict(res[0] if isinstance(res, (tuple, list)) else res)

    # -------------------------------------------------------------- Bild-/Video-Studio
    def preload_model(
        self, model_id: str = DEFAULT_MODEL, loras: list[dict[str, Any]] | None = None, family_hint: str = ""
    ) -> dict[str, Any]:
        msg = self._predict(
            "/preload_model", model_id=model_id, lang=self.lang,
            loras_json=json.dumps(loras) if loras else "", family_hint=family_hint,
        )
        msg_txt = msg[0] if isinstance(msg, (tuple, list)) else msg
        seconds = _rx(re.compile(r"\(([0-9.]+)s"), str(msg_txt), float)
        return {"ok": status_ok(msg_txt), "model_id": model_id, "elapsed_seconds": seconds, "message": msg_txt}

    def unload_models(self) -> dict[str, Any]:
        res = self._predict("/unload_models", lang=self.lang)
        msg = res[0] if isinstance(res, (tuple, list)) else res
        m = _HEAP_RE.search(str(msg))
        return {
            "ok": status_ok(msg),
            "message": msg,
            "heap_before_gib": float(m.group(1)) if m else None,
            "heap_after_gib": float(m.group(2)) if m else None,
        }

    def generate_image(
        self,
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
        dest: str | Path | None = None,
        loras: list[dict[str, Any]] | None = None,
        filter_name: str = "default",
        save_local: bool = True,
        family_hint: str = "",
        num_frames: int = 1,
    ) -> dict[str, Any]:
        require_gpu_approval(session_unlock, confirm_gpu)
        res = self._predict(
            "/generate_image",
            prompt=prompt, model_id=model_id, negative_prompt=negative_prompt,
            width=int(width), height=int(height), steps=int(steps), guidance=float(guidance),
            seed=float(seed), session_unlock=True, confirm_gpu=True, lang=self.lang,
            loras_json=json.dumps(loras) if loras else "", filter_name=filter_name or "default",
            family_hint=family_hint or "", num_frames=int(num_frames),
        )
        img, file_out, log = res[0], res[1], res[2]
        trace_html = res[3] if len(res) > 3 else ""
        meta: dict[str, Any] = {}
        ok = bool(img)
        if isinstance(log, str):
            try:
                meta = json.loads(log)
                ok = ok and "file" in meta
            except ValueError:
                ok = False
        temp_img = unwrap_file(img)
        temp_primary = unwrap_file(file_out)
        is_video = meta.get("modality") == "video" or (temp_primary or "").lower().endswith(".mp4")
        saved_poster = self._save_copy(temp_img, dest) if save_local else None
        saved_primary = self._save_copy(temp_primary) if (save_local and is_video and temp_primary) else saved_poster
        workarounds = meta.get("workarounds") or parse_trace_html(trace_html)
        return {
            "ok": ok,
            "modality": meta.get("modality", "video" if is_video else "image"),
            "run_mode": meta.get("run_mode"),
            "image_path": saved_poster,
            "video_path": saved_primary if is_video else None,
            "uri": meta.get("uri"),
            "remote_path": uri_to_remote_path(meta.get("uri")),
            "durable_prefix": meta.get("durable_prefix"),
            "latest_alias": meta.get("latest_alias"),
            "workarounds": workarounds,
            "metrics": meta.get("metrics"),
            "meta": meta,
            "log": log,
            "_temp_image": temp_img,  # Poster bzw. Bild für MCP-Thumbnail
        }

    # ------------------------------------------------------------ Blender / Jobs
    def install_blender(self) -> dict[str, Any]:
        msg = self._predict("/install_blender", lang=self.lang)
        return {"ok": status_ok(msg), "message": msg}

    def blender_render(
        self,
        script_code: str | None = None,
        script_path: str | Path | None = None,
        assets_zip: str | Path | None = None,
        samples: int = 32,
        device: str = "CPU",
        resolution_pct: int = 100,
        frame_start: int = 1,
        frame_end: int = 1,
        session_unlock: bool = False,
        confirm_gpu: bool = False,
        dest_dir: str | Path | None = None,
        collect_metrics: bool = False,
        save_local: bool = True,
    ) -> dict[str, Any]:
        dev = str(device).upper()
        if dev != "CPU":
            require_gpu_approval(session_unlock, confirm_gpu)
        if script_path is not None:
            script_code = Path(script_path).expanduser().read_text(encoding="utf-8")
        if not script_code:
            script_code = DEFAULT_CPU_SCENE
        res = self._predict(
            "/blender_render",
            script_code=script_code, assets_zip=self._upload(assets_zip), samples=int(samples),
            device=dev, resolution_pct=int(resolution_pct), frame_start=float(frame_start),
            frame_end=float(frame_end), session_unlock=bool(session_unlock), confirm_gpu=bool(confirm_gpu),
            lang=self.lang, collect_metrics=bool(collect_metrics),
        )
        gallery, zip_path, log = res[0], res[1], res[2]
        trace_html = res[3] if len(res) > 3 else ""
        metrics = res[4] if len(res) > 4 and isinstance(res[4], dict) else {}
        frames_raw = unwrap_files(gallery)
        if save_local:
            target_dir = Path(dest_dir).expanduser() if dest_dir else self.download_dir
            frames = [self._save_copy(f, target_dir / Path(f).name) for f in frames_raw]
            saved_zip = self._save_copy(unwrap_file(zip_path)) if zip_path else None
        else:
            frames, saved_zip = [], None
        exit_code = _rx(_EXIT_RE, log or "", int)
        ok = exit_code == 0 and len(frames_raw) > 0 and "TIMEOUT" not in (log or "")[:220]
        m_uri = _URI_RE.search(log or "")
        m_bucket = re.search(r"Bucket:\s*([^\s]+)", log or "")
        durable_prefix = (m_bucket.group(1).rstrip("/") if m_bucket else None)
        return {
            "ok": ok,
            "frames": [f for f in frames if f],
            "frames_count": len(frames_raw),
            "zip_path": saved_zip,
            "uri": m_uri.group(0) if m_uri else None,
            "remote_zip_path": uri_to_remote_path(m_uri.group(0)) if m_uri else None,
            "durable_prefix": durable_prefix,
            "latest_alias": f"home/owner/latest_blender.png" if ok else None,
            "exit_code": exit_code,
            "timed_out": "TIMEOUT" in (log or "")[:220],
            "device": _rx(_DEVICE_RE, log or "") or dev,
            "threads": _rx(_THREADS_RE, log or "", int),
            "duration_s": _rx(_DURATION_RE, log or "", float),
            "requested_gpu_s": _rx(_GPU_RE, log or "", float),
            "workarounds": parse_trace_html(trace_html),
            "metrics": metrics,
            "log": log,
            "_temp_image": frames_raw[0] if frames_raw else None,
        }

    def _run(self, api_name: str, **kwargs: Any) -> dict[str, Any]:
        res = self._predict(api_name, **kwargs)
        out_zip, log = res[0], res[1]
        trace_html = res[2] if len(res) > 2 else ""
        metrics = res[3] if len(res) > 3 and isinstance(res[3], dict) else {}
        zip_file = self._save_copy(unwrap_file(out_zip)) if out_zip else None
        stdout, stderr = "", ""
        if isinstance(log, str):
            if "--- STDERR ---" in log:
                head, stderr = log.split("--- STDERR ---", 1)
            else:
                head = log
            if "--- STDOUT ---" in head:
                head, stdout = head.split("--- STDOUT ---", 1)
            header = head
        else:
            header = str(log)
        m_uri = _URI_RE.search(header or "")
        exit_code = _rx(_EXIT_RE, header or "", int)
        return {
            "ok": exit_code == 0,
            "exit_code": exit_code,
            "timed_out": exit_code == 124,
            "duration_s": _rx(_DURATION_RE, header or "", float),
            "requested_gpu_s": _rx(_GPU_RE, header or "", float),
            "zip_path": zip_file,
            "uri": m_uri.group(0) if m_uri else None,
            "workarounds": parse_trace_html(trace_html),
            "metrics": metrics,
            "stdout": stdout.strip("\n"),
            "stderr": stderr.strip("\n"),
            "log": log,
        }

    def run_cpu(
        self,
        command: str,
        files_zip: str | Path | None = None,
        timeout: int = 120,
        sync_prefix: str = "",
        collect_metrics: bool = False,
    ) -> dict[str, Any]:
        return self._run(
            "/run_cpu",
            command=command, files_zip=self._upload(files_zip), timeout=int(timeout),
            sync_prefix=sync_prefix or "", lang=self.lang, collect_metrics=bool(collect_metrics),
        )

    def run_gpu(
        self,
        command: str,
        files_zip: str | Path | None = None,
        timeout: int = 60,
        sync_prefix: str = "",
        session_unlock: bool = False,
        confirm_gpu: bool = False,
        collect_metrics: bool = False,
    ) -> dict[str, Any]:
        require_gpu_approval(session_unlock, confirm_gpu)
        return self._run(
            "/run_gpu",
            command=command, files_zip=self._upload(files_zip), timeout=int(timeout),
            sync_prefix=sync_prefix or "", session_unlock=True, confirm_gpu=True, lang=self.lang,
            collect_metrics=bool(collect_metrics),
        )

    # ------------------------------------------------------------ Dateien/Jobs
    def list_files(self, prefix: str = "home/owner/") -> list[dict[str, Any]]:
        res = self._predict("/list_files", prefix=prefix, lang=self.lang)
        data = res[0] if isinstance(res, (tuple, list)) and len(res) == 1 else res
        _, rows = unwrap_table(data)
        out: list[dict[str, Any]] = []
        for r in rows:
            out.append(rows_to_dicts([r], FILE_COLUMNS)[0])
        return out

    def list_tree(self, prefix: str = "", depth: int = 2) -> list[dict[str, Any]]:
        res = self._predict("/list_tree", prefix=prefix, depth=int(depth))
        return res[0] if isinstance(res, (tuple, list)) and len(res) == 1 else (res or [])

    def publish_file(self, remote_path: str, make_public: bool = True) -> dict[str, Any]:
        res = self._predict("/publish_file", remote_path=remote_path, make_public=bool(make_public))
        msg = res[0] if isinstance(res, (tuple, list)) else res
        return {"ok": status_ok(msg), "message": msg, "remote_path": remote_path, "public": bool(make_public)}

    def cleanup_storage(
        self,
        keep_last: int = 30,
        max_age_hours: float = 24.0,
        include_bucket: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        res = self._predict(
            "/cleanup_storage",
            keep_last=int(keep_last), max_age_hours=float(max_age_hours),
            include_bucket=bool(include_bucket), confirm=bool(confirm),
        )
        data = res[0] if isinstance(res, (tuple, list)) and len(res) == 1 else res
        return dict(data or {})

    def cleanup_public(
        self,
        prefix: str = "gallery/",
        older_than_hours: float = 0.0,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Public-Bucket säubern (Owner/Agent): Default = Dry-Run; Kern-Tutorial bleibt serverseitig geschützt."""
        if float(older_than_hours) < 0:
            raise StudioClientError("`older_than_hours` muss >= 0 sein.")
        res = self._predict(
            "/cleanup_public",
            prefix=str(prefix), older_than_hours=float(older_than_hours), confirm=bool(confirm),
        )
        data = res[0] if isinstance(res, (tuple, list)) and len(res) == 1 else res
        return dict(data or {})

    def fetch_file(self, remote_path: str, dest: str | Path | None = None) -> dict[str, Any]:
        local, msg = self._predict("/fetch_file", remote_path=remote_path, lang=self.lang)
        saved = self._save_copy(unwrap_file(local), dest) if local else None
        return {"ok": bool(saved), "local_path": saved, "remote_path": remote_path, "message": msg}

    def list_jobs(self, sync: bool = False) -> list[dict[str, Any]]:
        api = "/sync_jobs" if sync else "/list_jobs"
        res = self._predict(api)  # beide Endpunkte nehmen 0 Parameter!
        data = res[0] if isinstance(res, (tuple, list)) and len(res) == 1 else res
        _, rows = unwrap_table(data)
        return rows_to_dicts(rows, JOB_COLUMNS)

    def sync_jobs(self) -> list[dict[str, Any]]:
        return self.list_jobs(sync=True)

    # ------------------------------------------------------- Einstellungen/Backup
    def save_settings(self, **settings: Any) -> dict[str, Any]:
        payload = self._settings_payload(settings)
        msg = self._predict("/save_settings", **payload)
        return {"ok": status_ok(msg), "settings": payload, "message": msg}

    def reload_settings(self) -> dict[str, Any]:
        res = self._predict("/reload_settings")
        items = list(res) if isinstance(res, (tuple, list)) else [res]
        keys = list(SAVE_SETTING_KEYS)
        cfg = {k: _update_value(items[i]) for i, k in enumerate(keys) if i < len(items)}
        msg = _update_value(items[len(keys)]) if len(items) > len(keys) else ""
        return {"ok": status_ok(msg), "settings": cfg, "message": msg}

    def export_backup(self, dest: str | Path | None = None, **settings: Any) -> dict[str, Any]:
        payload = self._settings_payload(settings)
        zip_path, msg = self._predict("/export_backup", **payload)
        saved = self._save_copy(unwrap_file(zip_path), dest)
        return {"ok": bool(saved) and status_ok(msg), "backup_path": saved, "message": msg}

    def import_backup(self, file_path: str | Path) -> dict[str, Any]:
        res = self._predict("/import_backup", uploaded=self._upload(file_path), current_lang=self.lang)
        msg = res[0] if isinstance(res, (tuple, list)) else res
        return {"ok": status_ok(msg), "message": msg}


# ============================================================================
# CLI
# ============================================================================
def _print_json(obj: Any) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--space", default=argparse.SUPPRESS, help="Space-ID '<owner>/<space>' oder Space-URL (Default: env AGENT_SPACE_ID)")
    common.add_argument("--lang", default=argparse.SUPPRESS, choices=["de", "en"], help="Sprache der Statusmeldungen (Default: de)")
    common.add_argument("--download-dir", default=argparse.SUPPRESS, help="Zielordner für Downloads (Default: ./studio_downloads)")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Ausgabe als maschinenlesbares JSON (für Shell-Agents)")

    p = argparse.ArgumentParser(
        prog="agent_client.py",
        parents=[common],
        description="Universeller Agent-Client & MCP-Brücke für HF Gradio Studio-Spaces (CPU-First, GPU Double-Lock).",
    )
    sub = p.add_subparsers(dest="cmd", parser_class=lambda **kw: argparse.ArgumentParser(parents=[common], **kw))
    sub.add_parser("api", help="Zeigt das Gradio-API-Schema des Spaces")
    sub.add_parser("health", help="System-, Storage- & GPU-Lock-Status (CPU)")

    t = sub.add_parser("top", help="Task-Manager-Snapshot: Host/Container, CPU/Heap-RAM, Prozesse (CPU)")
    t.add_argument("--workloads-only", action="store_true")
    t.add_argument("--sort", default="category", choices=["category", "cpu", "mem"])
    t.add_argument("--category", default="all", choices=["all", "system", "app", "tools", "ai"])
    t.add_argument("--limit", type=int, default=15)

    ps = sub.add_parser("ps", help="Prozessliste als Tabelle/JSON (CPU)")
    ps.add_argument("--workloads-only", action="store_true")
    ps.add_argument("--sort", default="category", choices=["category", "cpu", "mem"])
    ps.add_argument("--category", default="all", choices=["all", "system", "app", "tools", "ai"])
    ps.add_argument("--limit", type=int, default=40)

    k = sub.add_parser("kill", help="Prozess per SIGTERM/SIGKILL beenden (benötigt --confirm)")
    k.add_argument("pid", type=int)
    k.add_argument("--force", action="store_true", help="SIGKILL statt SIGTERM")
    k.add_argument("--confirm", action="store_true", help="Pflicht-Bestätigung für Kill")

    c = sub.add_parser("cpu", help="Shell/Python-Befehl im Space auf CPU ausführen (0 GPU-Kosten)")
    c.add_argument("command")
    c.add_argument("--zip", dest="files_zip", default=None, help="Lokales ZIP mit Eingabedateien")
    c.add_argument("--timeout", type=int, default=120)
    c.add_argument("--sync-prefix", default="", help="Bucket-Ordner für Delta-Sync, z. B. home/owner/workspaces/projekt")
    c.add_argument("--metrics", action="store_true", help="Opt-in: Peak-PSS/RSS & CPU-Zeit aufzeichnen")

    g = sub.add_parser("gpu", help="Befehl im @spaces.GPU-Worker ausführen (KOSTENPFLICHTIG, benötigt --confirm-gpu)")
    g.add_argument("command")
    g.add_argument("--zip", dest="files_zip", default=None)
    g.add_argument("--timeout", type=int, default=60)
    g.add_argument("--sync-prefix", default="")
    g.add_argument("--metrics", action="store_true")
    g.add_argument("--confirm-gpu", action="store_true", help="Nur nach expliziter User-Freigabe setzen!")

    sub.add_parser("blender-install", help="Stellt portables Blender aus /data/tools wieder her (CPU)")

    b = sub.add_parser("blender", help="Blender Cycles Render (Default: CPU = 0 GPU-Kosten)")
    b.add_argument("script", nargs="?", default=None, help="Lokale .py-Blenderszene (Default: eingebaute Demo)")
    b.add_argument("--samples", type=int, default=32)
    b.add_argument("--device", default="CPU", help="CPU (Default, gratis) oder OPTIX/CUDA (GPU!)")
    b.add_argument("--resolution-pct", type=int, default=100)
    b.add_argument("--frames", default="1:1", help="Frame-Range START:ENDE (Default 1:1)")
    b.add_argument("--zip", dest="assets_zip", default=None, help="Assets-ZIP (.blend/Texturen)")
    b.add_argument("--metrics", action="store_true", help="Opt-in: Peak-PSS/RSS & CPU-Zeit aufzeichnen")
    b.add_argument("--confirm-gpu", action="store_true", help="Pflicht bei --device != CPU nach User-Freigabe")

    pre = sub.add_parser("preload", help="Diffusion-Modell auf CPU im Hauptprozess laden (0 GPU-Kosten)")
    pre.add_argument("model", nargs="?", default=DEFAULT_MODEL)
    sub.add_parser("unload", help="Geladene Modelle aus dem Hauptprozess-RAM entfernen (CPU)")

    im = sub.add_parser("image", help="FLUX/SDXL-Bild generieren (GPU! Benötigt --confirm-gpu nach User-Freigabe)")
    im.add_argument("prompt")
    im.add_argument("--model", default=DEFAULT_MODEL)
    im.add_argument("--negative", default="")
    im.add_argument("--width", type=int, default=512)
    im.add_argument("--height", type=int, default=512)
    im.add_argument("--steps", type=int, default=2)
    im.add_argument("--guidance", type=float, default=0.0)
    im.add_argument("--seed", type=int, default=-1, help="-1 = Zufallsseed (Default)")
    im.add_argument("--out", default=None, help="Zieldatei für das PNG")
    im.add_argument("--confirm-gpu", action="store_true", help="Nur nach expliziter User-Freigabe setzen!")

    f = sub.add_parser("files", help="Dateien im Bucket auflisten (CPU)")
    f.add_argument("prefix", nargs="?", default="home/owner/")

    tr_p = sub.add_parser("tree", help="Bucket-Verzeichnisbaum (Linux-Layout) anzeigen (CPU)")
    tr_p.add_argument("prefix", nargs="?", default="")
    tr_p.add_argument("--depth", type=int, default=2)

    pub = sub.add_parser("publish", help="Datei nach public_showcase_files/ veröffentlichen (Owner-only, CPU)")
    pub.add_argument("remote_path")
    pub.add_argument("--unpublish", action="store_true", help="Veröffentlichung zurücknehmen")

    cl = sub.add_parser("cleanup", help="Retention für /tmp & agent//btmp/ (Default: Dry-Run, Owner-only)")
    cl.add_argument("--keep-last", type=int, default=30)
    cl.add_argument("--max-age-hours", type=float, default=24.0)
    cl.add_argument("--local-only", action="store_true")
    cl.add_argument("--confirm", action="store_true", help="Ohne --confirm läuft NUR ein Dry-Run!")

    clp = sub.add_parser("cleanup-public", help="Public-Bucket aufräumen, z. B. gallery/ oder pages/ (Default: Dry-Run, Owner-only)")
    clp.add_argument("--prefix", default="gallery/", help="gallery/, pages/, uploads/, tmp/, agent/ oder btmp/ (Kern-Tutorial geschützt)")
    clp.add_argument("--older-than-hours", type=float, default=0.0)
    clp.add_argument("--confirm", action="store_true", help="Ohne --confirm läuft NUR ein Dry-Run!")

    fe = sub.add_parser("fetch", help="Datei aus dem Bucket herunterladen (CPU)")
    fe.add_argument("remote_path")
    fe.add_argument("--out", default=None, help="Lokaler Zielpfad")

    j = sub.add_parser("jobs", help="Job-Historie anzeigen (CPU)")
    j.add_argument("--sync", action="store_true", help="Vorher mit Storage synchronisieren")

    be = sub.add_parser("backup-export", help="Settings + History + AGENTS.md als ZIP exportieren (CPU, ohne Secrets)")
    be.add_argument("--out", default=None, help="Ziel-ZIP-Pfad")

    bi = sub.add_parser("backup-import", help="Backup (ZIP oder config.json) importieren (CPU)")
    bi.add_argument("file")

    sub.add_parser("mcp", help="Startet den lokalen MCP-Stdio-Server (für beliebige MCP-kompatible Clients)")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    # SUPPRESS im gemeinsamen Parent-Parser verhindert, dass Subparser vorher gesetzte Flags zurücksetzen.
    for _key, _default in (("space", None), ("lang", None), ("download_dir", None), ("json", False)):
        if not hasattr(args, _key):
            setattr(args, _key, _default)
    cmd = args.cmd or "api"

    if cmd == "mcp":
        from mcp_server import run_stdio
        run_stdio()
        return 0

    sc = StudioClient(space_id=args.space, lang=args.lang, download_dir=args.download_dir)
    as_json = bool(getattr(args, "json", False))

    try:
        if cmd == "api":
            print(sc.client.view_api())
            return 0
        if cmd == "health":
            res = sc.health()
            if as_json:
                _print_json(res)
            else:
                _print_json(res.get("system", res))
                print("Storage:", json.dumps(res.get("storage", {}), ensure_ascii=False))
                print("GPU-Lock:", json.dumps(res.get("gpu_lock", {}), ensure_ascii=False))
            return 0
        if cmd == "top":
            snap = sc.top(only_workloads=args.workloads_only, sort_by=args.sort, limit=args.limit, category=args.category)
            if as_json:
                _print_json(snap)
            else:
                hw, m = snap["hardware"], snap["metrics"]
                host_cpus = hw.get("host", {}).get("cpus", "?")
                mem_mb = m.get("mem") or {}
                heap_txt = f"Heap {mem_mb.get('anon_gib', '?')} GiB (Cache {mem_mb.get('file_cache_gib', '?')} GiB)" if mem_mb else f"RAM {m.get('mem_pct', '?')}%"
                print(
                    f"Role: {snap.get('role')} · Mode: {hw['runtime_mode']} · CPU: {m.get('cpu_pct')}% "
                    f"({hw['container']['cpus']}/{host_cpus} Threads) · {heap_txt} · "
                    f"Aktive Workloads: {snap.get('active_workloads', 0)}"
                )
                for r in snap["processes"]:
                    prot = "[PROT]" if r["protected"] else ""
                    mem_val = r.get("pss_mib", r.get("rss_mib"))
                    print(
                        f"  [{r.get('category', '?'):<6}] PID {r['pid']!s:<6} {str(r['name']):<16} CPU {r['cpu_pct']!s:>5}%  "
                        f"PSS {mem_val!s:>8} MiB  Thr {r['threads']!s:<3} Actor={r.get('actor')} Job={r['job_id']} {prot}"
                    )
            return 0
        if cmd == "ps":
            res = sc.list_processes(only_workloads=args.workloads_only, sort_by=args.sort, limit=args.limit, category=args.category)
            if as_json:
                _print_json(res)
            else:
                for r in res:
                    mem_val = r.get("pss_mib", r.get("rss_mib"))
                    print(f"[{r.get('category', '?'):<6}] {r['pid']!s:<7} {str(r['name']):<16} {r['cpu_pct']!s:>6}% {mem_val!s:>9} MiB  {r['job_id']}  {r['cmdline']}")
            return 0
        if cmd == "kill":
            res = sc.kill_process(pid=args.pid, signal_name="SIGKILL" if args.force else "SIGTERM", confirm=args.confirm)
            _print_json(res) if as_json else print(res["message"])
            return 0 if res["ok"] else 1
        if cmd in ("cpu", "gpu"):
            if cmd == "cpu":
                res = sc.run_cpu(args.command, files_zip=args.files_zip, timeout=args.timeout, sync_prefix=args.sync_prefix, collect_metrics=args.metrics)
            else:
                res = sc.run_gpu(
                    args.command, files_zip=args.files_zip, timeout=args.timeout, sync_prefix=args.sync_prefix,
                    session_unlock=args.confirm_gpu, confirm_gpu=args.confirm_gpu, collect_metrics=args.metrics,
                )
            if as_json:
                _print_json(res)
            else:
                print(res["log"])
                if res["zip_path"]:
                    print(f"\nOutput-ZIP (lokal): {res['zip_path']}")
                if res["uri"]:
                    print(f"Bucket-URI: {res['uri']}")
            return 0 if res["ok"] else 1
        if cmd in ("blender-install", "preload", "unload", "backup-import"):
            if cmd == "blender-install":
                res = sc.install_blender()
            elif cmd == "preload":
                res = sc.preload_model(args.model)
            elif cmd == "unload":
                res = sc.unload_models()
            else:
                res = sc.import_backup(args.file)
            _print_json(res) if as_json else print(res["message"])
            return 0 if res["ok"] else 1
        if cmd == "blender":
            f_start, _, f_end = str(args.frames).partition(":")
            res = sc.blender_render(
                script_path=args.script, assets_zip=args.assets_zip, samples=args.samples, device=args.device,
                resolution_pct=args.resolution_pct, frame_start=int(f_start or 1), frame_end=int(f_end or f_start or 1),
                session_unlock=args.confirm_gpu, confirm_gpu=args.confirm_gpu, collect_metrics=args.metrics,
            )
            if as_json:
                _print_json(res)
            else:
                print("\n".join((res["log"] or "").splitlines()[:4]))
                for f in res["frames"]:
                    print("Frame:", f)
                if res["zip_path"]:
                    print("ZIP:", res["zip_path"])
            return 0 if res["ok"] else 1
        if cmd == "image":
            res = sc.generate_image(
                prompt=args.prompt, model_id=args.model, negative_prompt=args.negative,
                width=args.width, height=args.height, steps=args.steps, guidance=args.guidance, seed=args.seed,
                session_unlock=args.confirm_gpu, confirm_gpu=args.confirm_gpu, dest=args.out,
            )
            if as_json:
                _print_json(res)
            elif res["ok"]:
                print("Bild:", res["image_path"])
                print("Bucket-URI:", res["uri"])
                print("GPU-Wall-Sekunden:", res["meta"].get("gpu_call_wall_s"), "/ reserviert:", res["meta"].get("requested_gpu_duration_s"))
            else:
                print(res["log"])
            return 0 if res["ok"] else 1
        if cmd == "files":
            _print_json(sc.list_files(args.prefix))
            return 0
        if cmd == "tree":
            _print_json(sc.list_tree(args.prefix, depth=args.depth))
            return 0
        if cmd == "publish":
            res = sc.publish_file(args.remote_path, make_public=not args.unpublish)
            _print_json(res) if as_json else print(res["message"])
            return 0 if res["ok"] else 1
        if cmd == "cleanup":
            res = sc.cleanup_storage(
                keep_last=args.keep_last, max_age_hours=args.max_age_hours,
                include_bucket=not args.local_only, confirm=args.confirm,
            )
            _print_json(res)
            return 0 if "error" not in res else 1
        if cmd == "cleanup-public":
            res = sc.cleanup_public(prefix=args.prefix, older_than_hours=args.older_than_hours, confirm=args.confirm)
            _print_json(res)
            return 0 if "error" not in res else 1
        if cmd == "fetch":
            res = sc.fetch_file(args.remote_path, dest=args.out)
            _print_json(res) if as_json else print(res["local_path"] or res["message"])
            return 0 if res["ok"] else 1
        if cmd == "jobs":
            _print_json(sc.list_jobs(sync=args.sync))
            return 0
        if cmd == "backup-export":
            res = sc.export_backup(dest=args.out)
            _print_json(res) if as_json else print(f"{res['backup_path']}\n{res['message']}")
            return 0 if res["ok"] else 1
    except StudioClientError as exc:
        err = {"ok": False, "error": type(exc).__name__, "message": str(exc)}
        if as_json:
            _print_json(err)
        else:
            print(f"[CLIENT-BLOCK] {exc}", file=sys.stderr)
        return 2

    parser.error(f"Unbekannter Befehl: {cmd}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
