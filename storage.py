"""Persistenz-Schicht: Privater HF Bucket (/data) + dedizierter Public-Bucket (/public_files) + API-Fallback.

Zwei-Bucket-Trennung (Warum: Demo-Seiten/Galerie dürfen öffentlich lesbar sein, Owner-Daten niemals):
  * Virtueller API-Pfad `public_showcase_files/<key>` wird – sofern gemountet/freigegeben – DIREKT im
    eigenen Public-Bucket (`AGENT_PUBLIC_MOUNT_PATH=/public_files`, `<user>/public_showcase_files`) unter
    `<key>` abgelegt. Ohne zweiten Bucket (z. B. einfacher Fork) greift der Fallback `<privat>/public_showcase_files/<key>`.
  * Schreibzugriffe auf den Public-Bucket laufen ausschließlich über Owner-geguardete App-Endpunkte
    (`/publish_file`, `/cleanup_public`, Owner-Uploads). Gäste können dort nur lesen.
  * Private Bucket-Auswahl ignoriert Buckets mit Blattnamen `public_showcase_files` (alphabetische Token-Scopes!).

Privates Layout unter /data:
  public_showcase_files/     – NUR Fallback, wenn kein eigener Public-Bucket gemountet/konfiguriert ist
  home/owner/                – Owner-Outputs, Workspaces, config.json
  home/users/<hf_user>/      – Gast-Namespace (falls Gast-Ausführung aktiviert wird)
  agent/                     – temporäre Agent-Aufgaben (mit Retention)
  btmp/                      – kurzlebige Transfers/Staging (mit Retention)
  logs/                      – gescrubbte Logs + jobs_<actor>.json
  modules/                   – Checkpoints, LoRAs, Filter, Presets
  bucket_rules/              – index.json, retention.json, publish.json
  dumps/                     – Debug-/Crash-Bundles (nur Owner + dev)
  backups/<YYYYMMDD_HHMMSS>/ – Zeitstempel-Backups
  docs/                      – interne Space-Notizen/AGENTS-Snapshots
  tools/                     – unverändert: Blender-Archiv-Cache
  misc/<...>                 – Auffangordner für unbekannte Top-Level-Pfade bei Schreibzugriffen

Legacy-Migration: `state/config.json`, `state/jobs.json` und alte `agent/{images,blender,tasks}` bleiben
für den Owner lesend als Fallback erhalten; nichts Altes wird ungefragt gelöscht.
"""
from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from huggingface_hub import HfApi

from runtime_config import (
    Actor,
    SENSITIVE_ENV_RE,
    VISITOR_ACTOR,
    get_config,
    get_logger,
    get_secrets,
    register_identity_pinner,
    scrub,
)

log = get_logger("storage")

PUBLIC_ROOT = "public_showcase_files"

BUCKET_ROOTS = (
    PUBLIC_ROOT,
    "home",
    "agent",
    "btmp",
    "logs",
    "modules",
    "bucket_rules",
    "dumps",
    "backups",
    "docs",
    "tools",
    "misc",
)
PUBLIC_ROOT_SET = {PUBLIC_ROOT, "public"}  # "public" bleibt als Legacy-Alias les-/schreibbar auf PUBLIC_ROOT gemappt
PUBLIC_INDEX_NAME = "public_index.json"
# Kern-Tutorial & Landingpage werden von /cleanup_public NIE angefasst (nur bewusstes Überschreiben durch Owner).
PUBLIC_PROTECTED_KEYS = {"manifest.json", "index.html", PUBLIC_INDEX_NAME}
PUBLIC_PROTECTED_PREFIXES = ("steps/",)
PUBLIC_CLEANABLE_PREFIXES = ("gallery/", "pages/", "uploads/", "tmp/", "agent/", "btmp/")
# Offensichtliche Schlüssel-/Secret-Dateien gehören niemals in einen weltlesbaren Bucket.
PUBLIC_SECRET_NAME_RE = re.compile(
    r"(^|/)(\.env(\..*)?|[^/]*id_(?:rsa|ed25519|ecdsa)[^/]*|[^/]*\.(?:pem|key|p12|pfx|keystore)|owner_identity\.json|credentials[^/]*)$",
    re.IGNORECASE,
)
LEGACY_ROOTS = ("state",)
JOB_DIR_RE = re.compile(r"^\d{8}_\d{6}_[a-z0-9]+_[0-9a-f]{6}$")
OWNER_ACTOR = Actor(
    actor_id="owner",
    role="owner",
    display_name="owner",
    home_prefix="home/owner",
    can_execute=True,
    can_admin=True,
    can_view_instances=True,
    can_view_internals=True,
)

DEFAULT_CONFIG: dict[str, Any] = {
    "image_model": "black-forest-labs/FLUX.1-schnell",
    "image_steps": 4,
    "image_guidance": 0.0,
    "image_width": 1024,
    "image_height": 1024,
    "blender_samples": 64,
    "blender_device": "CPU",
    "blender_resolution_pct": 100,
    "auto_upload_outputs": True,
    "bucket_prefix": "home/owner",
    "language": "auto",
    "loras": [],
    "active_filter": "default",
    # Reine Starter-Favoriten für das Dropdown – KEINE Whitelist! Jedes HF-Repo kann dynamisch geladen werden.
    "favorite_models": ["black-forest-labs/FLUX.1-schnell", "stabilityai/sdxl-turbo"],
}

LOCK = threading.RLock()
_STORE_SINGLETON: "HFStorage | None" = None


def work_root() -> Path:
    return Path(get_config().work_dir)


def local_root() -> Path:
    return Path(get_config().local_dir)


def mount_root() -> Path:
    return Path(get_config().mount_path)


def public_mount_root() -> Path:
    return Path(get_config().public_mount_path)


class UnsafePathError(ValueError):
    """Pfad verlässt den erlaubten Root (`..`, absoluter Pfad, NUL, Symlink-Escape)."""


class AccessDeniedError(PermissionError):
    """Rolle darf diesen Bucket-Pfad nicht lesen/schreiben."""


def safe_relpath(remote_path: str | None, *, allow_empty: bool = False) -> str:
    """Normalisiert Pfade und blockiert Traversal (`../`), Laufwerke, NUL und absolute Host-Pfade."""
    raw = str(remote_path or "").replace("\\", "/").strip()
    if "\x00" in raw:
        raise UnsafePathError("NUL-Byte im Pfad nicht erlaubt / NUL byte rejected.")
    from_public_bucket_uri = False
    if raw.startswith("hf://buckets/"):
        parts = raw[len("hf://buckets/"):].split("/", 2)
        # Dedizierter Public-Bucket (`hf://buckets/<user>/public_showcase_files/gallery/x.png`) trägt den
        # Schlüssel OHNE führendes `public_showcase_files/` -> virtuellen Root wieder voranstellen.
        from_public_bucket_uri = len(parts) == 3 and parts[1] == PUBLIC_ROOT
        raw = parts[2] if len(parts) == 3 else ""
    if re.match(r"^[A-Za-z]:", raw):
        raise UnsafePathError(f"Laufwerkspfad nicht erlaubt / Drive path rejected: {remote_path!r}")
    had_leading_slash = raw.startswith("/")
    raw = raw.lstrip("/")
    norm = posixpath.normpath(raw) if raw else ""
    if norm in ("", "."):
        if allow_empty:
            return ""
        raise UnsafePathError("Leerer Pfad nicht erlaubt / Empty path rejected.")
    if norm == ".." or norm.startswith("../"):
        raise UnsafePathError(f"Pfad verlässt Speicher-Root / Path escapes root: {remote_path!r}")
    if had_leading_slash and (norm == "public_files" or norm.startswith("public_files/")):
        # Bequemlichkeit: echter Mount-Pfad `/public_files/<key>` -> virtueller `public_showcase_files/<key>`
        norm = norm[len("public_files"):].lstrip("/")
        return f"{PUBLIC_ROOT}/{norm}" if norm else PUBLIC_ROOT
    top = norm.split("/", 1)[0].lower()
    if top in {"proc", "sys", "dev", "etc"} or (had_leading_slash and top not in PUBLIC_ROOT_SET and top not in BUCKET_ROOTS):
        raise UnsafePathError(
            f"Absoluter Host-/Systempfad nicht erlaubt (nur Bucket-Wurzeln wie /home, /{PUBLIC_ROOT}): {remote_path!r}"
        )
    if from_public_bucket_uri and norm != PUBLIC_ROOT and not norm.startswith(PUBLIC_ROOT + "/"):
        return f"{PUBLIC_ROOT}/{norm}"
    if norm == "public":
        return PUBLIC_ROOT
    if norm.startswith("public/"):
        return f"{PUBLIC_ROOT}/{norm[len('public/'):]}"
    return norm


def route_write_path(remote_path: str) -> str:
    """Unbekannte Top-Level-Ordner landen beim Schreiben automatisch unter `misc/`."""
    rel = safe_relpath(remote_path)
    top = rel.split("/", 1)[0]
    if top in BUCKET_ROOTS:
        return rel
    if top in LEGACY_ROOTS:
        # alte `state/...`-Writes werden auf die neuen Ziele abgebildet
        rest = rel.split("/", 1)[1] if "/" in rel else ""
        if rest == "config.json":
            return "home/owner/config.json"
        if rest.startswith("jobs"):
            return f"logs/{rest}"
        return f"bucket_rules/{rest or 'legacy.json'}"
    return f"misc/{rel}"


def can_persist_private(actor: Actor | None) -> bool:
    """Darf dieser Actor dauerhaft in den privaten Bucket schreiben?

    Warum: Showcase-Gäste (ohne explizites AGENT_GUEST_CAN_EXECUTE=1) dürfen weder Render-Artefakte
    noch pro-Session-Joblogs (`logs/jobs_guest_*.json`) im privaten Bucket anhäufen. Ihre Demo-Ausgaben
    bleiben flüchtig im Job-Workspace und werden direkt an den Browser geliefert.
    """
    act = actor or OWNER_ACTOR
    return act.is_owner or get_config().guest_can_execute


def check_actor_path(actor: Actor | None, remote_path: str, *, write: bool = False) -> str:
    """Zentrale Allowlist: Gäste lesen NUR `public_showcase_files/` + eigenes Home, schreiben nie fremde Pfade."""
    rel = safe_relpath(remote_path)
    act = actor or OWNER_ACTOR
    if act.is_owner:
        return route_write_path(rel) if write else rel
    if write:
        if not get_config().guest_can_execute:
            raise AccessDeniedError("Schreibzugriff im Showcase-Modus nur für Owner / Owner-only in showcase mode.")
        if not (rel == act.home_prefix or rel.startswith(act.home_prefix + "/")):
            raise AccessDeniedError(f"Gast darf nur in `{act.home_prefix}/` schreiben / outside guest namespace.")
        return route_write_path(rel)
    # Gäste dürfen lesend NUR die öffentliche Showcase-Wurzel sehen – plus (optional) ihr eigenes Home.
    if rel == PUBLIC_ROOT or rel.startswith(PUBLIC_ROOT + "/"):
        return rel
    if rel == act.home_prefix or rel.startswith(act.home_prefix + "/"):
        return rel
    raise AccessDeniedError(
        f"Für Gäste ist nur `{PUBLIC_ROOT}/` (und das eigene Gast-Home) sichtbar / only `{PUBLIC_ROOT}/` is public."
    )


def sanitize_config(cfg: dict[str, Any]) -> dict[str, Any]:
    clean = {k: v for k, v in cfg.items() if not SENSITIVE_ENV_RE.search(k)}
    if "bucket_prefix" in clean:
        try:
            clean["bucket_prefix"] = safe_relpath(str(clean["bucket_prefix"])) or "home/owner"
        except UnsafePathError:
            clean["bucket_prefix"] = "home/owner"
    if not isinstance(clean.get("loras"), list):
        clean["loras"] = []
    if not isinstance(clean.get("favorite_models"), list):
        clean["favorite_models"] = list(DEFAULT_CONFIG["favorite_models"])
    clean["favorite_models"] = [str(m)[:160] for m in clean["favorite_models"] if isinstance(m, str) and m.strip()][:12]
    return clean


def _is_real_mountpoint(path: Path) -> bool:
    """Prüft /proc/self/mountinfo (erkennt FUSE-Mounts wie hf-mount zuverlässig)."""
    try:
        target = str(path.resolve())
        for line in Path("/proc/self/mountinfo").read_text("utf-8").splitlines():
            fields = line.split()
            if len(fields) >= 5:
                mp = fields[4].replace("\\040", " ").replace("\\011", "\t")
                if mp == target:
                    return True
        return False
    except OSError:
        return os.path.ismount(str(path))


def _write_read_probe(path: Path) -> bool:
    probe = path / f".agent_probe_{os.getpid()}"
    try:
        probe.write_bytes(b"ok")
        ok = probe.read_bytes() == b"ok"
        probe.unlink(missing_ok=True)
        return ok
    except OSError:
        return False


def _write_durable(path: Path, payload: bytes) -> None:
    """Atomarer Datei-Write über `.part` + `os.replace` + Verzeichnis-fsync."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.part")
    with open(tmp, "wb") as fh:
        fh.write(payload)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    try:
        dfd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass  # manche FUSE-Implementierungen erlauben kein dir-fsync


def make_thumbnail(image_path: str | Path, max_px: int = 384, out_path: Path | None = None) -> Path | None:
    """Erzeugt ein kleines JPEG-Thumbnail (Default max. 384 px) für UI-Karten & MCP-ImageContent."""
    src = Path(image_path)
    if not src.is_file() or src.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
        return None
    try:
        from PIL import Image

        dst = out_path or src.with_name(f"{src.stem}_thumb.jpg")
        with Image.open(src) as im:
            im = im.convert("RGB")
            im.thumbnail((max_px, max_px))
            im.save(dst, "JPEG", quality=82, optimize=True)
        return dst
    except Exception as exc:  # noqa: BLE001
        log.debug("Thumbnail fehlgeschlagen: %s", scrub(exc))
        return None


@dataclass(frozen=True)
class _Target:
    """Aufgelöstes Speicherziel eines virtuellen Pfads (privater vs. dedizierter Public-Bucket)."""

    is_public: bool
    bucket_id: str
    key: str            # Schlüssel INNERHALB von bucket_id / base
    base: Path | None   # Mount-Wurzel für `key` (None = reiner API-Zugriff)
    label: str          # Anzeigequelle in Tabellen/Index (kein Secret)


class HFStorage:
    def __init__(self) -> None:
        cfg = get_config()
        self.token = get_secrets().hf_token
        self.api = HfApi(token=self.token)
        self.notes: list[str] = []
        self.last_error: str = ""
        self.hf_user: str = ""
        self.scoped_buckets: list[str] = []
        self.scoped_datasets: list[str] = []

        if self.token and not self.token.startswith("hf_TEST"):
            try:
                who = self.api.whoami(token=self.token)
                self.hf_user = who.get("name") or ""
                fg = (((who.get("auth") or {}).get("accessToken") or {}).get("fineGrained") or {})
                for ent in fg.get("scoped") or []:
                    entity = ent.get("entity") or {}
                    etype, ename = entity.get("type"), entity.get("name")
                    if not ename:
                        continue
                    if etype == "bucket":
                        self.scoped_buckets.append(ename)
                    elif etype == "dataset":
                        self.scoped_datasets.append(ename)
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"whoami: {scrub(exc)}"

        # Privater vs. öffentlicher Bucket strikt trennen:
        # Warum: Fine-Grained Tokens listen Scopes alphabetisch -> `<user>/public_showcase_files` käme vor
        # `<user>/<space_name>` als scoped_buckets[0] und dürfte NIEMALS als privater Bucket gewählt werden!
        private_scoped = [b for b in self.scoped_buckets if b.rsplit("/", 1)[-1] != PUBLIC_ROOT]
        public_scoped = [b for b in self.scoped_buckets if b.rsplit("/", 1)[-1] == PUBLIC_ROOT]
        if cfg.bucket_override:
            self.bucket_id = cfg.bucket_override
        elif cfg.space_id and cfg.space_id in private_scoped:
            self.bucket_id = cfg.space_id
        elif private_scoped:
            self.bucket_id = private_scoped[0]
        elif cfg.space_id:
            self.bucket_id = cfg.space_id
        else:
            self.bucket_id = f"{self.hf_user}/agent-bucket" if self.hf_user else ""

        if cfg.public_bucket_override:
            self.public_bucket_id = cfg.public_bucket_override
        elif public_scoped:
            self.public_bucket_id = public_scoped[0]
        else:
            self.public_bucket_id = ""
        if self.public_bucket_id and self.public_bucket_id == self.bucket_id:
            # Gleiche ID -> kein dedizierter Bucket; nutze Präfix `public_showcase_files/` darin.
            self.public_bucket_id = ""
        self.public_api_ready = False

        # Auto-Dataset: AGENT_DATASET_REPO_OVERRIDE ("none" = aus) -> genau 1 scoped dataset -> aus
        override = cfg.dataset_override.strip()
        if override.lower() == "none":
            self.dataset_repo = ""
        elif override:
            self.dataset_repo = override
        elif len(self.scoped_datasets) == 1:
            self.dataset_repo = self.scoped_datasets[0]
        else:
            self.dataset_repo = ""
            if len(self.scoped_datasets) > 1:
                self.notes.append("Mehrere Datasets im Token freigegeben – nutze Mount; setze AGENT_DATASET_REPO_OVERRIDE für API-Spiegel.")

        mp = mount_root()
        self.mount_verified = _is_real_mountpoint(mp) if mp.exists() else False
        writable = mp.is_dir() and os.access(mp, os.W_OK) and _write_read_probe(mp)
        if self.mount_verified or cfg.mount_override:
            self.mount_active = bool(writable)
        else:
            self.mount_active = False
            if writable:
                self.notes.append(f"{mp} ist beschreibbar, aber kein echter Mountpunkt – nutze API-Fallback statt flüchtigem Ordner.")

        pmp = public_mount_root()
        self.public_mount_verified = _is_real_mountpoint(pmp) if pmp.exists() else False
        pub_writable = pmp.is_dir() and os.access(pmp, os.W_OK) and _write_read_probe(pmp)
        if self.public_mount_verified or cfg.public_mount_override:
            self.public_mount_active = bool(pub_writable)
        else:
            self.public_mount_active = False

        self._ensure_remote()
        ldir = local_root()
        ldir.mkdir(parents=True, exist_ok=True)
        self.jobs_file = ldir / "jobs.json"
        self.config_file = ldir / "config.json"
        try:
            self._ensure_layout_dirs()
        except Exception as exc:  # noqa: BLE001
            log.debug("Layout-Init: %s", scrub(exc))
        register_identity_pinner(pin_owner_sub)

    # ------------------------------------------------------------------ setup & status
    def has_dedicated_public(self) -> bool:
        return bool(self.public_mount_active or self.public_api_ready)

    def _target(self, remote_path: str, *, allow_empty: bool = False) -> _Target:
        rel = safe_relpath(remote_path, allow_empty=True)
        if rel == PUBLIC_ROOT or rel.startswith(PUBLIC_ROOT + "/"):
            sub = rel[len(PUBLIC_ROOT) :].lstrip("/")
            if not sub and not allow_empty:
                raise UnsafePathError("Kein Dateipfad innerhalb der Showcase-Wurzel angegeben.")
            if self.public_mount_active:
                return _Target(True, self.public_bucket_id, sub, public_mount_root(), f"public:{get_config().public_mount_path}")
            if self.public_api_ready:
                return _Target(True, self.public_bucket_id, sub, None, "public-api")
            key = f"{PUBLIC_ROOT}/{sub}" if sub else PUBLIC_ROOT
            base = mount_root() if self.mount_active else None
            return _Target(True, self.bucket_id, key, base, "mount:/data" if base else "bucket-api")
        if not rel and not allow_empty:
            raise UnsafePathError("Leerer Pfad nicht erlaubt / Empty path rejected.")
        base = mount_root() if self.mount_active else None
        return _Target(False, self.bucket_id, rel, base, "mount:/data" if base else "bucket-api")

    def _target_path(self, target: _Target) -> Path:
        if target.base is None:
            raise UnsafePathError(f"Kein Mount aktiv für {target.label}.")
        root = target.base.resolve()
        candidate = (root / target.key) if target.key else root
        resolved = candidate.resolve()
        if resolved != root and not resolved.is_relative_to(root):
            raise UnsafePathError(f"Pfad/Symlink verlässt Speicher-Root {root}: {target.key!r}")
        return resolved

    def _write_target(self, target: _Target, src: str | Path | bytes) -> None:
        if not target.key:
            raise UnsafePathError("Leerer Zielschlüssel / Empty target key.")
        if target.base is not None:
            dst = self._target_path(target)
            if isinstance(src, bytes):
                _write_durable(dst, src)
            else:
                # Copy -> .part -> os.replace: Gäste sehen niemals halb geschriebene Demo-Seiten/Bilder.
                dst.parent.mkdir(parents=True, exist_ok=True)
                tmp = dst.with_name(f"{dst.name}.{os.getpid()}.{threading.get_ident()}.part")
                shutil.copyfile(src, tmp)
                os.replace(tmp, dst)
            return
        if self.token and target.bucket_id:
            self.api.batch_bucket_files(target.bucket_id, add=[(src, target.key)], token=self.token)
            return
        raise RuntimeError("Kein persistenter Speicher verfügbar (weder Mount noch Bucket-API).")

    def _read_target_bytes(self, target: _Target, max_bytes: int = 4_000_000) -> bytes | None:
        if target.base is not None:
            p = self._target_path(target)
            if p.is_file() and not p.is_symlink() and p.stat().st_size <= max_bytes:
                return p.read_bytes()
            return None
        if self.token and target.bucket_id:
            import tempfile

            with tempfile.TemporaryDirectory(prefix="aw_pubread_", dir=str(local_root())) as td:
                dst = Path(td) / "obj.bin"
                try:
                    self.api.download_bucket_files(
                        target.bucket_id, files=[(target.key, dst)], raise_on_missing_files=True, token=self.token
                    )
                    if dst.is_file() and dst.stat().st_size <= max_bytes:
                        return dst.read_bytes()
                except Exception:  # noqa: BLE001 – fehlendes Seed/Index ist kein Fehler
                    return None
        return None

    def _delete_target(self, target: _Target) -> bool:
        if not target.key:
            return False
        if target.base is not None:
            p = self._target_path(target)
            if p.is_symlink():
                raise UnsafePathError(f"Symlink-Löschung verweigert: {target.key!r}")
            if p.is_file():
                p.unlink()
                return True
            return False
        if self.token and target.bucket_id:
            self.api.batch_bucket_files(target.bucket_id, delete=[target.key], token=self.token)
            return True
        return False

    def _iter_target(self, target: _Target, *, recursive: bool = True, max_items: int = 300) -> list[dict[str, Any]]:
        """Listet Dateien eines Ziels als `{key, size, mtime}` – Mount-Walk ODER `list_bucket_tree` (hub >=2.6)."""
        out: list[dict[str, Any]] = []
        if target.base is not None:
            base_root = target.base.resolve()
            start = self._target_path(target)
            if start.is_file() and not start.is_symlink():
                st = start.stat()
                return [{"key": start.relative_to(base_root).as_posix(), "size": st.st_size, "mtime": st.st_mtime}]
            if not start.is_dir():
                return []
            if recursive:
                for r, dirs, fns in os.walk(start):
                    dirs[:] = [d for d in dirs if not (Path(r) / d).is_symlink()]
                    if len(Path(r).relative_to(start).parts) >= 4:
                        dirs[:] = []
                    for fn in fns:
                        if fn.endswith(".part") or fn.startswith(".agent_probe"):
                            continue
                        p = Path(r) / fn
                        if p.is_symlink():
                            continue
                        try:
                            st = p.stat()
                            out.append({"key": p.relative_to(base_root).as_posix(), "size": st.st_size, "mtime": st.st_mtime})
                        except OSError:
                            continue
                        if len(out) >= max_items:
                            return out
            else:
                try:
                    for e in os.scandir(start):
                        if e.name.endswith(".part") or e.name.startswith(".agent_probe") or e.is_symlink():
                            continue
                        if e.is_file(follow_symlinks=False):
                            st = e.stat(follow_symlinks=False)
                            out.append({"key": Path(e.path).relative_to(base_root).as_posix(), "size": st.st_size, "mtime": st.st_mtime})
                            if len(out) >= max_items:
                                break
                except OSError:
                    pass
            out.sort(key=lambda x: float(x.get("mtime", 0)), reverse=True)
            return out
        if self.token and target.bucket_id:
            for ent in self.api.list_bucket_tree(
                target.bucket_id, prefix=target.key or None, recursive=recursive, token=self.token
            ):
                if getattr(ent, "type", None) != "file":
                    continue
                stamp = getattr(ent, "mtime", None) or getattr(ent, "uploaded_at", None)
                out.append(
                    {
                        "key": str(ent.path),
                        "size": int(getattr(ent, "size", 0) or 0),
                        "mtime": float(stamp.timestamp()) if stamp is not None else 0.0,
                    }
                )
                if len(out) >= max_items:
                    break
            out.sort(key=lambda x: float(x.get("mtime", 0)), reverse=True)
        return out

    def _ensure_layout_dirs(self) -> None:
        if self.mount_active:
            for root_name in BUCKET_ROOTS:
                if root_name == PUBLIC_ROOT and self.has_dedicated_public():
                    continue  # kein toter Doppel-Ordner im privaten Bucket
                (mount_root() / root_name).mkdir(parents=True, exist_ok=True)
            (mount_root() / "home/owner").mkdir(parents=True, exist_ok=True)
            legacy_pub = mount_root() / PUBLIC_ROOT
            if self.has_dedicated_public() and legacy_pub.is_dir() and any(legacy_pub.iterdir()):
                note = f"Legacy `{PUBLIC_ROOT}/` im privaten Mount vorhanden – dedizierter Public-Bucket ist aktiv; Altdateien unverändert gelassen."
                if note not in self.notes:
                    self.notes.append(note)
            rules = self._mount_file("bucket_rules/retention.json")
            if not rules.exists():
                cfg = get_config()
                _write_durable(
                    rules,
                    json.dumps(
                        {
                            "keep_last": cfg.retention_keep_last,
                            "max_age_hours": cfg.retention_max_age_hours,
                            "managed_roots": ["agent", "btmp"],
                            "never_touch": ["home", PUBLIC_ROOT, "backups", "tools", "modules", "docs", "bucket_rules"],
                            "public_cleanup_endpoint": "/cleanup_public",
                            "public_cleanable_prefixes": list(PUBLIC_CLEANABLE_PREFIXES),
                            "public_protected": sorted(PUBLIC_PROTECTED_KEYS) + list(PUBLIC_PROTECTED_PREFIXES),
                        },
                        indent=2,
                    ).encode("utf-8"),
                )
        self._seed_showcase()

    def _seed_showcase(self) -> None:
        """Legt beim ersten Start Mini-Tutorial + Landingpage unter `public_showcase_files/` an (nie überschreiben)."""
        real_api = bool(self.token and not self.token.startswith("hf_TEST") and (self.public_api_ready or self.bucket_id))
        if not (self.mount_active or self.public_mount_active or real_api):
            return
        seeds: dict[str, str] = {
            f"{PUBLIC_ROOT}/manifest.json": json.dumps(
                {
                    "version": 1,
                    "title": {"de": "Agent Workstation – Live-Demo & Tutorial", "en": "Agent Workstation – Live Demo & Tutorial"},
                    "steps": [
                        {
                            "id": "welcome",
                            "md": f"{PUBLIC_ROOT}/steps/01_welcome.md",
                            "title": {"de": "1 · Was ist das?", "en": "1 · What is this?"},
                        },
                        {
                            "id": "first_render",
                            "md": f"{PUBLIC_ROOT}/steps/02_first_render.md",
                            "scene_py": f"{PUBLIC_ROOT}/steps/02_first_render.py",
                            "title": {"de": "2 · Dein erster Cycles-Render", "en": "2 · Your first Cycles render"},
                        },
                        {
                            "id": "agents",
                            "md": f"{PUBLIC_ROOT}/steps/03_agents.md",
                            "title": {"de": "3 · Mit eigenen KI-Agenten bauen", "en": "3 · Build with your own AI agents"},
                        },
                    ],
                },
                indent=2,
                ensure_ascii=False,
            ),
            f"{PUBLIC_ROOT}/steps/01_welcome.md": (
                "## DE – Reine Rechenpower für deine Agenten\n\n"
                "Dieser Space ist eine **Open-Source Agent Workstation** (AGPL-3.0): Blender Cycles, beliebige "
                "Diffusers-Bild-/Video-Pipelines und ein isolierter Task-Runner auf Hugging Face ZeroGPU.\n\n"
                "- **Cold Run:** Modell/Blender wird einmalig entpackt oder in den RAM geladen (0 GPU-Kosten).\n"
                "- **Warm Run:** Liegt bereits im RAM → startet fast sofort.\n"
                "- **Showcase:** Gäste sehen nur `public_showcase_files/`. Eigene Daten, Keys & Modelle bleiben privat.\n\n"
                "Klicke auf **Weiter**, um selbst eine Szene zu rendern!\n\n---\n\n"
                "## EN – Raw compute power for your agents\n\n"
                "An **open-source Agent Workstation** (AGPL-3.0): Blender Cycles, dynamic Diffusers image/video "
                "pipelines and a sandboxed task runner on Hugging Face ZeroGPU. Guests only see `public_showcase_files/`.\n"
            ),
            f"{PUBLIC_ROOT}/steps/02_first_render.md": (
                "## DE – In 10 Sekunden zum ersten Bild\n\n"
                "1. Klicke unten auf **„Beispiel-Szene ins Blender-Lab laden“**.\n"
                "2. Wechsle in den Tab **Blender-Lab** und klicke **Rendern**.\n"
                "3. **Ohne Login:** Mini-CPU-Demo (8 Samples @ 256 px, 0 GPU-Kosten).\n"
                "4. **Mit HF-Login:** bis 32 Samples @ 512 px – optional auf **deiner eigenen ZeroGPU-Quota** "
                "(Device `OPTIX` + Bestätigungshaken). Deine Quota, niemals die des Space-Betreibers!\n\n---\n\n"
                "## EN – First render in 10 seconds\n\n"
                "Load the example scene into **Blender Lab** and hit **Render**. Anonymous visitors get a tiny "
                "CPU demo (0 GPU cost). Signed-in HF users can run OPTIX on **their own ZeroGPU quota**.\n"
            ),
            f"{PUBLIC_ROOT}/steps/02_first_render.py": (
                "import bpy, math\n"
                "bpy.ops.object.select_all(action='SELECT')\n"
                "bpy.ops.object.delete()\n"
                "bpy.ops.mesh.primitive_monkey_add(location=(0, 0, 0.4))\n"
                "obj = bpy.context.active_object\n"
                "bpy.ops.object.shade_smooth()\n"
                "mat = bpy.data.materials.new('DemoGold'); mat.use_nodes = True\n"
                "bsdf = mat.node_tree.nodes['Principled BSDF']\n"
                "bsdf.inputs['Base Color'].default_value = (0.85, 0.55, 0.18, 1)\n"
                "bsdf.inputs['Metallic'].default_value = 1.0\n"
                "bsdf.inputs['Roughness'].default_value = 0.22\n"
                "obj.data.materials.append(mat)\n"
                "bpy.ops.mesh.primitive_plane_add(size=20, location=(0, 0, -0.8))\n"
                "bpy.ops.object.camera_add(location=(3.2, -3.2, 2.2))\n"
                "cam = bpy.context.active_object\n"
                "cam.rotation_euler = (-cam.location).to_track_quat('-Z', 'Y').to_euler()\n"
                "bpy.context.scene.camera = cam\n"
                "bpy.ops.object.light_add(type='AREA', location=(2.5, -2, 4))\n"
                "l = bpy.context.active_object; l.data.energy = 700; l.data.size = 3\n"
                "l.rotation_euler = (-l.location).to_track_quat('-Z', 'Y').to_euler()\n"
                "bpy.context.scene.render.resolution_x = 512\n"
                "bpy.context.scene.render.resolution_y = 512\n"
            ),
            f"{PUBLIC_ROOT}/steps/03_agents.md": (
                "## DE – Dein Agent baut & verwaltet den Space\n\n"
                "1. Forke/dupliziere diesen Space (privat, ZeroGPU reicht für den Einstieg – PRO gibt dir tägliches GPU-Kontingent).\n"
                "2. Setze Secrets: `AGENT_HF_TOKEN` (nur Space + Bucket Rechte!), `SPACE_DEBUG_MODE=dev`, `AGENT_ALLOW_GPU=0`.\n"
                "3. Verbinde `mcp_server.py` oder `agent_client.py` mit deinem bevorzugten MCP-fähigen Agenten.\n"
                "4. Sag deinem Agenten: *„Lies AGENTS.md und docs/RULES.md. Baue mir Tool X per Pull Request – CPU first, kein GPU ohne mein Go.“*\n\n"
                "**Sicherheit:** Private Signaturschlüssel bleiben immer lokal bei dir. Der Space ist reine Rechenkiste + Mailbox.\n\n---\n\n"
                "## EN – Let your agent build & manage it\n\n"
                "Duplicate the Space privately, set scoped secrets (`AGENT_ALLOW_GPU=0` first), connect `mcp_server.py`, "
                "and let your MCP agent work via PRs under `AGENTS.md` + `docs/RULES.md`. Private keys stay local.\n"
            ),
            f"{PUBLIC_ROOT}/index.html": self._demo_index_html(),
        }
        for rel, content in seeds.items():
            tgt = self._target(rel)
            exists = (
                self._target_path(tgt).is_file()
                if tgt.base is not None
                else self._read_target_bytes(tgt, max_bytes=128) is not None
            )
            if not exists:
                try:
                    self._write_target(tgt, content.encode("utf-8"))
                    self._public_index_add(rel, len(content.encode("utf-8")), source=tgt.label)
                except Exception as exc:  # noqa: BLE001 – z. B. read-only Public-Mount darf App-Start nicht blockieren
                    self.notes.append(f"Showcase-Seed {rel}: {scrub(exc)}")

    def _demo_index_html(self) -> str:
        """Statische, extern-ressourcenfreie Demo-Seite für den Public-Bucket (liest nur `manifest.json` + Index)."""
        cfg = get_config()
        space_id = scrub(cfg.space_id or "<INPUT_SPACE_ID>")
        space_url = f"https://huggingface.co/spaces/{space_id}" if "/" in space_id else "#"
        return f"""<!doctype html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Agent Workstation – Showcase</title>
<style>
body{{font:15px/1.55 system-ui,sans-serif;max-width:860px;margin:32px auto;padding:0 16px;background:#0f172a;color:#e2e8f0}}
a{{color:#60a5fa}} .card{{background:#1e293b;border:1px solid #334155;border-radius:10px;padding:14px 16px;margin:10px 0}}
code,pre{{background:#0b1220;border-radius:6px;padding:2px 5px}} pre{{padding:10px;overflow:auto;font-size:12px}}
.pill{{display:inline-block;border:1px solid #475569;border-radius:999px;padding:2px 9px;font-size:12px;margin-right:6px}}
</style></head><body>
<p><span class="pill">AGPL-3.0</span><span class="pill">CPU first · 0 GPU default</span><span class="pill">Public bucket: read-only for guests</span></p>
<h1>Agent Workstation – Live-Demo &amp; Showcase</h1>
<p>Diese Seite liegt vollständig im öffentlichen Showcase-Bucket. Private Daten, Modelle, Keys und Jobs bleiben im privaten Bucket.</p>
<p><a href="{space_url}">Interaktive App &amp; Tutorial im Space öffnen</a></p>
<div id="steps">Lade <code>manifest.json</code>…</div>
<div class="card"><b>Veröffentlichte Galerie</b><ul id="gallery"><li>Siehe <a href="public_index.json">public_index.json</a></li></ul></div>
<script>
fetch('manifest.json').then(r=>r.json()).then(m=>{{
  const el=document.getElementById('steps'); el.innerHTML='';
  (m.steps||[]).forEach(s=>{{
    const d=document.createElement('div'); d.className='card';
    const h=document.createElement('h3'); h.textContent=(s.title&&(s.title.de||s.title.en))||s.id||'Step'; d.appendChild(h);
    const p=document.createElement('p'); const a=document.createElement('a'); a.href=s.md; a.textContent=s.md; p.appendChild(a); d.appendChild(p);
    if(s.scene_py){{const q=document.createElement('p');const c=document.createElement('a');c.href=s.scene_py;c.textContent='Blender-Beispiel: '+s.scene_py;q.appendChild(c);d.appendChild(q);}}
    el.appendChild(d);
  }});
}}).catch(()=>{{document.getElementById('steps').textContent='manifest.json nicht erreichbar.';}});
</script></body></html>"""

    def showcase_content(self) -> dict[str, Any]:
        """Öffentlich lesbare Tutorial-Inhalte (ausschließlich aus `public_showcase_files/`)."""
        manifest_rel = f"{PUBLIC_ROOT}/manifest.json"
        raw = self.download_file(manifest_rel, local_root() / "showcase_manifest.json", actor=VISITOR_ACTOR)
        if raw is None:
            return {"steps": [], "title": {"de": "Showcase", "en": "Showcase"}}
        try:
            manifest = json.loads(raw.read_text("utf-8"))
        except Exception:  # noqa: BLE001
            return {"steps": [], "title": {"de": "Showcase", "en": "Showcase"}}
        steps_out: list[dict[str, Any]] = []
        for st in manifest.get("steps", [])[:12]:
            md_rel = check_actor_path(VISITOR_ACTOR, str(st.get("md") or ""), write=False)
            md_file = self.download_file(md_rel, local_root() / f"sc_{len(steps_out)}.md", actor=VISITOR_ACTOR)
            entry = {
                "id": str(st.get("id") or f"step_{len(steps_out)}"),
                "title": st.get("title") if isinstance(st.get("title"), dict) else {"de": str(st.get("title") or ""), "en": str(st.get("title") or "")},
                "markdown": md_file.read_text("utf-8", errors="replace")[:24000] if md_file else "",
                "has_scene": False,
            }
            if st.get("scene_py"):
                try:
                    sc_rel = check_actor_path(VISITOR_ACTOR, str(st["scene_py"]), write=False)
                    sc_file = self.download_file(sc_rel, local_root() / f"sc_{len(steps_out)}.py", actor=VISITOR_ACTOR)
                    if sc_file:
                        entry["scene_code"] = sc_file.read_text("utf-8", errors="replace")[:8000]
                        entry["has_scene"] = True
                except (UnsafePathError, AccessDeniedError):
                    pass
            steps_out.append(entry)
        gallery_rows = self.list_outputs(f"{PUBLIC_ROOT}/gallery/", limit=12, actor=VISITOR_ACTOR)
        return {"title": manifest.get("title") or {}, "steps": steps_out, "gallery": gallery_rows}

    def _ensure_remote(self) -> None:
        if not self.token:
            if not self.mount_active and not self.public_mount_active:
                self.last_error = "Kein Token & kein Mount – nur flüchtiger lokaler Speicher (/tmp)."
            return
        real_token = bool(self.token and not self.token.startswith("hf_TEST"))
        # Dedizierten Public-Bucket NUR lesend prüfen: App legt niemals ungefragt öffentliche Buckets an
        # und verändert niemals die Sichtbarkeit bestehender Buckets (Safe-Mode).
        if self.public_bucket_id and not self.public_mount_active and real_token:
            try:
                info = self.api.bucket_info(self.public_bucket_id, token=self.token)
                self.public_api_ready = info is not None
            except Exception as exc:  # noqa: BLE001
                self.notes.append(
                    f"Public-Bucket `{self.public_bucket_id}` per API nicht erreichbar – Fallback `{PUBLIC_ROOT}/` im privaten Speicher."
                )
                log.debug("Public-Bucket-Info: %s", scrub(exc))
        if self.bucket_id and self.bucket_id.rsplit("/", 1)[-1] != PUBLIC_ROOT and not self.mount_active and real_token:
            try:
                self.api.create_bucket(self.bucket_id, private=True, exist_ok=True, token=self.token)
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"Bucket: {scrub(exc)}"
        if self.dataset_repo and self.token and not self.token.startswith("hf_TEST"):
            try:
                if not self.api.repo_exists(self.dataset_repo, repo_type="dataset", token=self.token):
                    self.api.create_repo(self.dataset_repo, repo_type="dataset", private=True, exist_ok=True, token=self.token)
            except Exception as exc:  # noqa: BLE001
                ds_name = self.dataset_repo
                self.dataset_repo = ""
                msg = f"Dataset {ds_name} deaktiviert ({type(exc).__name__}); Mount /data bleibt primärer Speicher."
                self.notes.append(msg)
                self.last_error = scrub(exc)

    @property
    def mount_path(self) -> str | None:
        return str(mount_root()) if self.mount_active else None

    @property
    def public_mount_path(self) -> str | None:
        return str(public_mount_root()) if self.public_mount_active else None

    def status(self) -> dict[str, Any]:
        mode = ("mounted-bucket" if self.mount_verified else "local-dir-override") if self.mount_active else ("api" if self.token else "local-tmp")
        pub_mode = (
            ("mounted-public-bucket" if self.public_mount_verified else "local-public-override")
            if self.public_mount_active
            else ("public-api" if self.public_api_ready else ("private-prefix-fallback" if self.mount_active or self.token else "local-tmp"))
        )
        return {
            "hf_user": self.hf_user,
            "token_active": bool(self.token),
            "mount_active": self.mount_active,
            "mount_verified": self.mount_verified,
            "mount_path": self.mount_path,
            "bucket_id": self.bucket_id or None,
            "public_bucket_id": self.public_bucket_id or (self.bucket_id if not self.has_dedicated_public() else None) or None,
            "public_mount_active": self.public_mount_active,
            "public_mount_verified": self.public_mount_verified,
            "public_mount_path": self.public_mount_path,
            "public_dedicated": self.has_dedicated_public(),
            "public_mode": pub_mode,
            "public_max_file_mb": get_config().public_max_file_mb,
            "dataset_repo": self.dataset_repo or None,
            "mode": mode,
            "notes": [scrub(n) for n in self.notes],
            "last_error": scrub(self.last_error),
        }

    # ------------------------------------------------------------------ path guards
    def _mount_file(self, remote_path: str) -> Path:
        """Routet auch `public_showcase_files/...` korrekt auf den dedizierten Public-Mount (Symlink-geprüft)."""
        return self._target_path(self._target(remote_path, allow_empty=True))

    def uri_for(self, remote_path: str) -> str:
        rel = safe_relpath(remote_path, allow_empty=True)
        if not rel:
            return f"hf://buckets/{self.bucket_id}" if self.bucket_id else ""
        tgt = self._target(rel)
        return f"hf://buckets/{tgt.bucket_id}/{tgt.key}" if tgt.bucket_id else rel

    def actor_work_dir(self, actor: Actor | None, kind: str) -> Path:
        import uuid

        act = actor or OWNER_ACTOR
        safe_actor = re.sub(r"[^A-Za-z0-9_.:-]", "_", act.actor_id).replace(":", "_")
        stamp = time.strftime("%Y%m%d_%H%M%S")
        d = work_root() / safe_actor / f"{stamp}_{kind}_{uuid.uuid4().hex[:6]}"
        d.mkdir(parents=True, exist_ok=True)
        (d / "home").mkdir(exist_ok=True)
        (d / "tmp").mkdir(exist_ok=True)
        try:
            os.chmod(work_root() / safe_actor, 0o700)
            os.chmod(d, 0o700)
        except OSError:
            pass
        return d

    # ------------------------------------------------------------------ json state (config & per-actor jobs)
    def load_config(self) -> dict[str, Any]:
        cfg = dict(DEFAULT_CONFIG)
        if self.mount_active:
            for candidate in ("home/owner/config.json", "state/config.json"):  # neu -> Legacy-Fallback
                p = self._mount_file(candidate)
                if p.is_file():
                    try:
                        cfg.update(sanitize_config(json.loads(p.read_text("utf-8"))))
                        _write_durable(self.config_file, json.dumps(cfg, indent=2, ensure_ascii=False).encode("utf-8"))
                        if candidate.startswith("state/"):
                            self.notes.append("Config aus Legacy `state/config.json` gelesen; nächster Save schreibt `home/owner/config.json`.")
                        return cfg
                    except Exception:  # noqa: BLE001
                        continue
        if self.token and self.dataset_repo:
            try:
                from huggingface_hub import hf_hub_download

                path = hf_hub_download(repo_id=self.dataset_repo, filename="config.json", repo_type="dataset", token=self.token)
                cfg.update(sanitize_config(json.loads(Path(path).read_text("utf-8"))))
                self.save_config(cfg, push=False)
                return cfg
            except Exception:  # noqa: BLE001
                pass
        if self.config_file.exists():
            try:
                cfg.update(sanitize_config(json.loads(self.config_file.read_text("utf-8"))))
            except Exception:  # noqa: BLE001
                pass
        return cfg

    def save_config(self, cfg: dict[str, Any], push: bool = True) -> dict[str, Any]:
        clean = sanitize_config(cfg)
        with LOCK:
            _write_durable(self.config_file, json.dumps(clean, indent=2, ensure_ascii=False).encode("utf-8"))
            if push:
                self._write_state_json("home/owner/config.json", clean)
        return clean

    def _write_state_json(self, bucket_rel: str, data: Any, mirror_name: str | None = None) -> None:
        payload = json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")
        if self.mount_active:
            try:
                _write_durable(self._mount_file(bucket_rel), payload)
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"Mount-Write: {scrub(exc)}"
        elif self.token and self.bucket_id:
            try:
                self.api.batch_bucket_files(self.bucket_id, add=[(payload, bucket_rel)], token=self.token)
            except Exception as exc:  # noqa: BLE001
                self.last_error = scrub(exc)

        if self.token and self.dataset_repo and mirror_name:
            try:
                self.api.upload_file(
                    path_or_fileobj=payload,
                    path_in_repo=mirror_name,
                    repo_id=self.dataset_repo,
                    repo_type="dataset",
                    token=self.token,
                    commit_message=f"Update {mirror_name} @ {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}",
                )
            except Exception as exc:  # noqa: BLE001
                self.last_error = scrub(exc)
                log.debug("Dataset-Mirror %s: %s", mirror_name, scrub(exc))

    def _jobs_bucket_rel(self, actor: Actor | None) -> str:
        act = actor or OWNER_ACTOR
        safe = re.sub(r"[^A-Za-z0-9_.-]", "_", act.actor_id.replace(":", "_"))
        return f"logs/jobs_{safe}.json"

    def _ephemeral_jobs_file(self, act: Actor) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_.-]", "_", act.actor_id.replace(":", "_"))
        return self.jobs_file.parent / f"jobs_ephemeral_{safe}.json"

    def load_jobs(self, actor: Actor | None = None) -> list[dict[str, Any]]:
        act = actor or OWNER_ACTOR
        if not can_persist_private(act):
            # Kein Bucket-Zugriff für flüchtige Showcase-Sessions (weder lesend noch schreibend).
            p = self._ephemeral_jobs_file(act)
            if p.is_file():
                try:
                    data = json.loads(p.read_text("utf-8"))
                    return data if isinstance(data, list) else []
                except Exception:  # noqa: BLE001
                    return []
            return []
        candidates = [self._jobs_bucket_rel(act)]
        if act.is_owner:
            candidates.append("state/jobs.json")  # Legacy-Fallback
        if self.mount_active:
            for rel in candidates:
                p = self._mount_file(rel)
                if p.is_file():
                    try:
                        data = json.loads(p.read_text("utf-8"))
                        return data if isinstance(data, list) else []
                    except Exception:  # noqa: BLE001
                        continue
        if act.is_owner and self.jobs_file.exists():
            try:
                data = json.loads(self.jobs_file.read_text("utf-8"))
                return data if isinstance(data, list) else []
            except Exception:  # noqa: BLE001
                pass
        return []

    def sync_jobs(self, actor: Actor | None = None) -> int:
        act = actor or OWNER_ACTOR
        if not act.is_owner:
            return len(self.load_jobs(act))
        jobs = self.load_jobs(act)
        with LOCK:
            _write_durable(self.jobs_file, json.dumps(jobs, indent=2, ensure_ascii=False).encode("utf-8"))
        return len(jobs)

    def log_job(self, kind: str, status: str, details: dict[str, Any], actor: Actor | None = None) -> dict[str, Any]:
        act = actor or OWNER_ACTOR
        clean_details = json.loads(scrub(json.dumps(details, ensure_ascii=False)))
        if not can_persist_private(act) and isinstance(clean_details, dict):
            # Flüchtige Gast-Sessions: keine Tracebacks/Host-Pfade ablegen, kleiner lokaler Ring (max. 20).
            clean_details.pop("error", None)
            clean_details.pop("metrics", None)
        entry = {
            "ts": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
            "epoch": time.time(),
            "actor": act.actor_id,
            "kind": kind,
            "status": status,
            "details": clean_details,
        }
        with LOCK:
            jobs = self.load_jobs(act)
            jobs.insert(0, entry)
            if not can_persist_private(act):
                jobs = jobs[:20]
                try:
                    self._ephemeral_jobs_file(act).write_text(
                        json.dumps(jobs, indent=2, ensure_ascii=False), "utf-8"
                    )
                except Exception:  # noqa: BLE001
                    pass
                return entry
            jobs = jobs[:200]
            if act.is_owner:
                _write_durable(self.jobs_file, json.dumps(jobs, indent=2, ensure_ascii=False).encode("utf-8"))
            self._write_state_json(self._jobs_bucket_rel(act), jobs, mirror_name="jobs.json" if act.is_owner else None)
        return entry

    def job_rows(self, actor: Actor | None = None, limit: int = 50) -> list[list[str]]:
        act = actor or OWNER_ACTOR
        if not act.is_owner:
            return []  # im Showcase keine fremden Prompts/URIs an Gäste
        rows: list[list[str]] = []
        for j in self.load_jobs(act)[: max(1, min(200, int(limit)))]:
            det = j.get("details", {})
            summary_parts = []
            for k in ("job_id", "device", "renders", "seed", "duration_s", "returncode", "uri", "error"):
                if det.get(k) is not None:
                    summary_parts.append(f"{k}={det[k]}")
            rows.append([str(j.get("ts", "")), str(j.get("kind", "")), str(j.get("status", "")), " · ".join(summary_parts)[:320]])
        return rows

    # ------------------------------------------------------------------ file index (bucket_rules/index.json)
    def _index_load(self) -> list[dict[str, Any]]:
        if not self.mount_active:
            return []
        for rel in ("bucket_rules/index.json", "state/file_index.json"):
            try:
                p = self._mount_file(rel)
                if p.is_file():
                    data = json.loads(p.read_text("utf-8"))
                    if isinstance(data, list):
                        return data
            except Exception:  # noqa: BLE001
                continue
        return []

    def _index_save(self, entries: list[dict[str, Any]]) -> None:
        if not self.mount_active:
            return
        try:
            _write_durable(
                self._mount_file("bucket_rules/index.json"),
                json.dumps(entries[:1200], ensure_ascii=False).encode("utf-8"),
            )
        except Exception as exc:  # noqa: BLE001
            log.debug("Index-Write: %s", scrub(exc))

    def _index_add(self, rel_path: str, size_bytes: int, source: str = "mount:/data") -> None:
        if rel_path == PUBLIC_ROOT or rel_path.startswith(PUBLIC_ROOT + "/"):
            self._public_index_add(rel_path, size_bytes, source=source)
            return
        if not self.mount_active:
            return
        with LOCK:
            entries = [e for e in self._index_load() if e.get("path") != rel_path and not str(e.get("path", "")).startswith(PUBLIC_ROOT + "/")]
            entries.insert(0, {"path": rel_path, "size": int(size_bytes), "ts": time.time(), "source": source})
            self._index_save(entries)

    def _index_remove_prefixes(self, prefixes: list[str]) -> None:
        if not self.mount_active or not prefixes:
            return
        priv = [p for p in prefixes if not (p == PUBLIC_ROOT or p.startswith(PUBLIC_ROOT + "/"))]
        if not priv:
            return
        with LOCK:
            entries = [e for e in self._index_load() if not any(str(e.get("path", "")).startswith(p) for p in priv)]
            self._index_save(entries)

    # ------------------------------------------------------------------ public index (im Public-Bucket selbst)
    def _public_index_load(self) -> list[dict[str, Any]]:
        try:
            raw = self._read_target_bytes(self._target(f"{PUBLIC_ROOT}/{PUBLIC_INDEX_NAME}"))
            data = json.loads(raw.decode("utf-8")) if raw else []
            return data if isinstance(data, list) else []
        except Exception:  # noqa: BLE001
            return []

    def _public_index_save(self, entries: list[dict[str, Any]]) -> None:
        try:
            self._write_target(
                self._target(f"{PUBLIC_ROOT}/{PUBLIC_INDEX_NAME}"),
                json.dumps(entries[:1200], ensure_ascii=False, indent=1).encode("utf-8"),
            )
        except Exception as exc:  # noqa: BLE001
            log.debug("Public-Index-Write: %s", scrub(exc))

    def _public_index_add(self, rel_path: str, size_bytes: int, source: str = "") -> None:
        rel = safe_relpath(rel_path)
        if rel == PUBLIC_ROOT:
            return
        key = rel[len(PUBLIC_ROOT) + 1 :] if rel.startswith(PUBLIC_ROOT + "/") else rel
        if key == PUBLIC_INDEX_NAME:
            return
        if not source:
            source = self._target(rel).label
        with LOCK:
            entries = [e for e in self._public_index_load() if e.get("path") != rel]
            entries.insert(0, {"path": rel, "key": key, "size": int(size_bytes), "ts": time.time(), "source": source})
            self._public_index_save(entries)

    def _public_index_remove(self, keys_or_prefixes: list[str]) -> None:
        if not keys_or_prefixes:
            return

        def _matches(entry_key: str) -> bool:
            for k in keys_or_prefixes:
                if k.endswith("/") and entry_key.startswith(k):
                    return True
                if not k.endswith("/") and entry_key == k:
                    return True
            return False

        with LOCK:
            kept = []
            for e in self._public_index_load():
                ek = str(e.get("key") or str(e.get("path", ""))[len(PUBLIC_ROOT) + 1 :])
                if not _matches(ek):
                    kept.append(e)
            self._public_index_save(kept)

    # ------------------------------------------------------------------ files (upload / download / delta-sync / publish)
    def upload_file(self, local_path: str | Path, remote_path: str, also_dataset: bool = False, actor: Actor | None = None) -> str:
        local_path = Path(local_path)
        act = actor or OWNER_ACTOR
        rel = check_actor_path(act, remote_path, write=True)
        tgt = self._target(rel)
        size_b = local_path.stat().st_size if local_path.is_file() else 0
        if tgt.is_public and PUBLIC_SECRET_NAME_RE.search(tgt.key):
            raise UnsafePathError("Secret-/Schlüsseldateien dürfen nicht im Public-Bucket abgelegt werden.")
        if tgt.is_public and size_b > get_config().public_max_file_mb * 1_000_000:
            raise ValueError(
                f"Public-Upload zu groß: {size_b / 1e6:.1f} MB > AGENT_PUBLIC_MAX_FILE_MB={get_config().public_max_file_mb}."
            )
        try:
            self._write_target(tgt, str(local_path))
            self._index_add(rel, size_b, source=tgt.label)
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"Upload ({tgt.label}): {scrub(exc)}"
            return f"local://{local_path}"

        # Niemals Public-Dateien oder Gast-Dateien ins private Owner-Dataset spiegeln.
        if also_dataset and act.is_owner and not tgt.is_public and self.token and self.dataset_repo:
            try:
                self.api.upload_file(
                    path_or_fileobj=str(local_path),
                    path_in_repo=rel,
                    repo_id=self.dataset_repo,
                    repo_type="dataset",
                    token=self.token,
                )
            except Exception as exc:  # noqa: BLE001
                self.last_error = scrub(exc)
        return self.uri_for(rel)

    def download_file(self, remote_path: str, local_path: str | Path, actor: Actor | None = None) -> Path | None:
        rel = check_actor_path(actor or OWNER_ACTOR, remote_path, write=False)
        local_path = Path(local_path)
        local_path.parent.mkdir(parents=True, exist_ok=True)
        tgt = self._target(rel)
        if tgt.base is not None:
            src = self._target_path(tgt)
            if src.is_file() and not src.is_symlink():
                shutil.copyfile(src, local_path)
                return local_path
            if not tgt.is_public:
                # unbekannte Alt-Pfade ggf. unter misc/ suchen (niemals für Gäste außerhalb ihrer Allowlist!)
                alt = self._target_path(self._target(f"misc/{rel}"))
                if alt.is_file() and not alt.is_symlink():
                    shutil.copyfile(alt, local_path)
                    return local_path
            return None
        if self.token and tgt.bucket_id:
            try:
                self.api.download_bucket_files(
                    tgt.bucket_id, files=[(tgt.key, str(local_path))], raise_on_missing_files=True, token=self.token
                )
                return local_path
            except Exception as exc:  # noqa: BLE001
                self.last_error = scrub(exc)
        return None

    def fetch_to_temp(self, remote_path: str, actor: Actor | None = None) -> tuple[Path | None, str]:
        import hashlib

        rel = check_actor_path(actor or OWNER_ACTOR, remote_path, write=False)
        digest = hashlib.sha256(rel.encode("utf-8")).hexdigest()[:12]
        dst = local_root() / "downloads" / f"{digest}_{Path(rel).name}"
        got = self.download_file(rel, dst, actor=actor)
        return got, rel

    def snapshot_manifest(self, root: str | Path) -> dict[str, tuple[int, int]]:
        """Leichtgewichtiges (mtime_ns, size)-Manifest für Delta-Erkennung vor/nach Jobs."""
        base = Path(root)
        manifest: dict[str, tuple[int, int]] = {}
        if not base.is_dir():
            return manifest
        for r, dirs, files in os.walk(base):
            dirs[:] = [d for d in dirs if not (Path(r) / d).is_symlink() and d not in {".git", "__pycache__", ".cache"}]
            for fn in files:
                p = Path(r) / fn
                try:
                    if p.is_symlink():
                        continue
                    st = p.stat()
                    manifest[p.relative_to(base).as_posix()] = (st.st_mtime_ns, st.st_size)
                except OSError:
                    continue
        return manifest

    @staticmethod
    def changed_files(before: dict[str, tuple[int, int]], after: dict[str, tuple[int, int]]) -> list[str]:
        return sorted(rel for rel, sig in after.items() if before.get(rel) != sig)

    def sync_files(self, local_root_dir: str | Path, rel_files: list[str], prefix: str, actor: Actor | None = None) -> tuple[str, int]:
        """Delta-Sync: kopiert NUR geänderte/neue Dateien zurück (gibt `(uri, bytes_synced)` zurück)."""
        act = actor or OWNER_ACTOR
        src_root = Path(local_root_dir).resolve()
        clean_prefix = check_actor_path(act, prefix, write=True) if prefix else act.home_prefix
        api_batches: dict[str, list[tuple[str, str]]] = {}
        total_bytes = 0
        for rel in rel_files:
            clean_rel = safe_relpath(rel)
            src = (src_root / clean_rel).resolve()
            if not src.is_relative_to(src_root) or not src.is_file() or src.is_symlink():
                continue
            dest_rel = f"{clean_prefix}/{clean_rel}" if clean_prefix else clean_rel
            tgt = self._target(dest_rel)
            size_b = src.stat().st_size
            if tgt.is_public and PUBLIC_SECRET_NAME_RE.search(tgt.key):
                raise UnsafePathError(f"Secret-Dateiname im Public-Sync blockiert: {Path(tgt.key).name}")
            if tgt.is_public and size_b > get_config().public_max_file_mb * 1_000_000:
                raise ValueError(f"Public-Sync über AGENT_PUBLIC_MAX_FILE_MB={get_config().public_max_file_mb}: {clean_rel}")
            if tgt.base is not None:
                dest = self._target_path(tgt)
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp = dest.with_name(f"{dest.name}.{os.getpid()}.{threading.get_ident()}.part")
                shutil.copy2(src, tmp)
                os.replace(tmp, dest)
                self._index_add(dest_rel, size_b, source=tgt.label)
            elif tgt.bucket_id:
                api_batches.setdefault(tgt.bucket_id, []).append((str(src), tgt.key))
            total_bytes += size_b
        if self.token:
            for bkt, pairs in api_batches.items():
                try:
                    self.api.batch_bucket_files(bkt, add=pairs, token=self.token)
                except Exception as exc:  # noqa: BLE001
                    self.last_error = scrub(exc)
        return self.uri_for(clean_prefix), total_bytes

    def sync_dir(self, local_dir: str | Path, prefix: str, actor: Actor | None = None) -> str:
        act = actor or OWNER_ACTOR
        after = self.snapshot_manifest(local_dir)
        uri, _ = self.sync_files(local_dir, sorted(after.keys()), prefix, actor=act)
        return uri

    def pull_dir(self, prefix: str, local_dir: str | Path, actor: Actor | None = None) -> bool:
        act = actor or OWNER_ACTOR
        clean_prefix = check_actor_path(act, prefix, write=False)
        local_dir = Path(local_dir)
        local_dir.mkdir(parents=True, exist_ok=True)
        tgt = self._target(clean_prefix, allow_empty=True)
        if tgt.base is not None:
            src_dir = self._target_path(tgt)
            if src_dir.is_dir():
                shutil.copytree(src_dir, local_dir, dirs_exist_ok=True, symlinks=False)
                return True
            return False
        if self.token and tgt.bucket_id:
            try:
                self.api.sync_bucket(
                    source=f"hf://buckets/{tgt.bucket_id}/{tgt.key}" if tgt.key else f"hf://buckets/{tgt.bucket_id}",
                    dest=str(local_dir), token=self.token, quiet=True,
                )
                return True
            except Exception as exc:  # noqa: BLE001
                self.last_error = scrub(exc)
        return False

    def _public_logical_key(self, tgt: _Target, key: str) -> str:
        """Logischer Public-Key OHNE `public_showcase_files/` – egal ob dedizierter Bucket oder Präfix-Fallback."""
        if tgt.is_public and not self.has_dedicated_public():
            if key == PUBLIC_ROOT:
                return ""
            if key.startswith(PUBLIC_ROOT + "/"):
                return key[len(PUBLIC_ROOT) + 1 :]
        return key

    def _public_rel_for_key(self, tgt: _Target, key: str) -> str:
        if tgt.is_public:
            lk = self._public_logical_key(tgt, key)
            return f"{PUBLIC_ROOT}/{lk}" if lk else PUBLIC_ROOT
        return key

    def list_outputs(self, prefix: str = "", limit: int = 80, actor: Actor | None = None) -> list[list[str]]:
        act = actor or VISITOR_ACTOR
        if not act.is_owner:
            prefix = prefix or f"{PUBLIC_ROOT}/"
            prefix = check_actor_path(act, prefix, write=False)  # erzwingt public_showcase_files/ oder eigenes Home
        clean_prefix = safe_relpath(prefix, allow_empty=True)
        limit = max(1, min(200, int(limit)))
        is_pub_req = clean_prefix == PUBLIC_ROOT or clean_prefix.startswith(PUBLIC_ROOT + "/")

        if is_pub_req:
            norm = clean_prefix.rstrip("/") + "/"
            indexed = [
                e for e in self._public_index_load()
                if str(e.get("path", "")).startswith(norm) and not str(e.get("path", "")).endswith("/" + PUBLIC_INDEX_NAME)
            ]
            if indexed:
                indexed.sort(key=lambda e: float(e.get("ts", 0)), reverse=True)
                return [
                    [str(e["path"]), f"{int(e.get('size', 0)) / 1e6:.2f} MB", str(e.get("source") or "public")]
                    for e in indexed[:limit]
                ]
            tgt = self._target(clean_prefix, allow_empty=True)
            try:
                found = self._iter_target(tgt, recursive=True, max_items=limit * 3)
            except Exception as exc:  # noqa: BLE001
                self.last_error = scrub(exc)
                return []
            rows: list[list[str]] = []
            for f in found:
                rel = self._public_rel_for_key(tgt, str(f["key"]))
                if not rel.startswith(norm) or rel.endswith("/" + PUBLIC_INDEX_NAME):
                    continue
                rows.append([rel, f"{int(f['size']) / 1e6:.2f} MB", tgt.label])
                if len(rows) >= limit:
                    break
            return rows

        rows = []
        if self.mount_active:
            norm_prefix = clean_prefix.rstrip("/") + "/" if clean_prefix else ""
            indexed = [
                e for e in self._index_load()
                if not norm_prefix or str(e.get("path", "")).startswith(norm_prefix) or str(e.get("path", "")) == clean_prefix.rstrip("/")
            ]
            if indexed:
                indexed.sort(key=lambda e: float(e.get("ts", 0)), reverse=True)
                return [[e["path"], f"{int(e.get('size', 0)) / 1e6:.2f} MB", e.get("source", "mount:/data")] for e in indexed[:limit]]

        tgt = self._target(clean_prefix, allow_empty=True)
        try:
            found = self._iter_target(tgt, recursive=True, max_items=limit * 3)
        except Exception as exc:  # noqa: BLE001
            self.last_error = scrub(exc)
            return []
        for f in found:
            if self.has_dedicated_public() and str(f["key"]).startswith(PUBLIC_ROOT + "/"):
                continue  # toter Legacy-Fallback-Ordner nicht doppelt zeigen
            rows.append([str(f["key"]), f"{int(f['size']) / 1e6:.2f} MB", tgt.label])
            if len(rows) >= limit:
                break
        return rows

    def list_tree(self, prefix: str = "", depth: int = 2, actor: Actor | None = None) -> list[dict[str, Any]]:
        """Kompakter Verzeichnisbaum über private UND öffentliche Wurzel (Mount oder Bucket-API)."""
        act = actor or VISITOR_ACTOR
        items: list[dict[str, Any]] = []
        depth = max(1, min(4, int(depth)))
        seen: set[str] = set()

        def _add(rel: str, name: str, is_dir: bool, size_b: int, lvl: int) -> None:
            if rel in seen or len(items) >= 250:
                return
            seen.add(rel)
            items.append({"path": rel, "name": name, "is_dir": is_dir, "size": int(size_b), "depth": int(lvl)})

        def _walk_mount(tgt: _Target, start: Path, lvl: int) -> None:
            if tgt.base is None or not start.is_dir():
                return
            base_root = tgt.base.resolve()
            try:
                entries = sorted(os.scandir(start), key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
            except OSError:
                return
            for e in entries[:80]:
                if e.name.endswith(".part") or e.name.startswith(".agent_probe") or e.is_symlink():
                    continue
                p = Path(e.path)
                key = p.relative_to(base_root).as_posix()
                rel = self._public_rel_for_key(tgt, key)
                is_dir = e.is_dir(follow_symlinks=False)
                size_b = 0 if is_dir else (e.stat(follow_symlinks=False).st_size if e.is_file(follow_symlinks=False) else 0)
                _add(rel, e.name, is_dir, size_b, lvl)
                if is_dir and lvl < depth and len(items) < 250:
                    _walk_mount(tgt, p, lvl + 1)

        def _walk_target(rel_root: str, label_name: str | None, lvl_root: int) -> None:
            tgt = self._target(rel_root, allow_empty=True)
            if tgt.base is None and not (self.token and tgt.bucket_id):
                return
            if rel_root not in seen:
                _add(rel_root, label_name or rel_root.split("/")[-1] or rel_root, True, 0, lvl_root)
            if tgt.base is not None:
                start = self._target_path(tgt)
                if start.is_dir():
                    _walk_mount(tgt, start, lvl_root + 1)
                return
            # API-Modus: ein gebündelter `list_bucket_tree`-Call statt N FUSE-/HTTP-Einzelscans
            try:
                base_pref = tgt.key.rstrip("/") + "/" if tgt.key else ""
                for ent in self.api.list_bucket_tree(tgt.bucket_id, prefix=tgt.key or None, recursive=True, token=self.token):
                    key = str(ent.path)
                    rest = key[len(base_pref) :] if base_pref and key.startswith(base_pref) else key
                    parts = [p for p in rest.split("/") if p]
                    if not parts or len(parts) > depth:
                        continue
                    for i, part in enumerate(parts):
                        is_last = i == len(parts) - 1
                        is_dir = not is_last or getattr(ent, "type", None) == "directory"
                        sub_key = base_pref + "/".join(parts[: i + 1])
                        rel = self._public_rel_for_key(tgt, sub_key)
                        sz = int(getattr(ent, "size", 0) or 0) if (is_last and not is_dir) else 0
                        _add(rel, part, is_dir, sz, lvl_root + 1 + i)
                    if len(items) >= 250:
                        break
            except Exception as exc:  # noqa: BLE001
                self.last_error = scrub(exc)

        if not act.is_owner:
            roots: list[tuple[str, str | None]] = [(PUBLIC_ROOT, PUBLIC_ROOT)]
            if act.is_hf_logged_in and self.mount_active:
                rp = self._mount_file(act.home_prefix)
                if rp.exists():
                    roots.append((act.home_prefix, "my_home"))
            if prefix:
                clean_req = check_actor_path(act, prefix, write=False)
                if clean_req != PUBLIC_ROOT:
                    roots = [(clean_req, "my_home" if clean_req == act.home_prefix else None)]
            for r, label in roots:
                _walk_target(r, label, 0)
            return items

        clean = safe_relpath(prefix, allow_empty=True)
        if not clean:
            _walk_target(PUBLIC_ROOT, PUBLIC_ROOT, 0)
            if self.mount_active:
                priv_tgt = self._target("", allow_empty=True)
                mroot = mount_root().resolve()
                try:
                    top_entries = sorted(os.scandir(mroot), key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
                except OSError:
                    top_entries = []
                for e in top_entries[:40]:
                    if e.name == PUBLIC_ROOT and self.has_dedicated_public():
                        continue
                    if e.name.endswith(".part") or e.name.startswith(".agent_probe") or e.is_symlink():
                        continue
                    p = Path(e.path)
                    is_dir = e.is_dir(follow_symlinks=False)
                    sz = 0 if is_dir else (e.stat(follow_symlinks=False).st_size if e.is_file(follow_symlinks=False) else 0)
                    _add(e.name, e.name, is_dir, sz, 0)
                    if is_dir and depth > 1:
                        _walk_mount(priv_tgt, p, 1)
            elif self.token and self.bucket_id:
                for ent in self.api.list_bucket_tree(self.bucket_id, recursive=False, token=self.token):
                    if getattr(ent, "type", None) == "directory" and ent.path == PUBLIC_ROOT and self.has_dedicated_public():
                        continue
                    is_dir = getattr(ent, "type", None) == "directory"
                    if is_dir and depth > 1:
                        _walk_target(str(ent.path), None, 0)
                    else:
                        _add(str(ent.path), str(ent.path).split("/")[-1], is_dir, int(getattr(ent, "size", 0) or 0), 0)
            return items

        if not act.is_owner:
            clean = check_actor_path(act, clean, write=False)
        _walk_target(clean, PUBLIC_ROOT if clean == PUBLIC_ROOT else None, 0)
        return items

    @staticmethod
    def public_target_for(remote_path: str) -> str:
        """Deterministisches Publish-Ziel: `gallery/<hash8>_<filename>`.

        Warum: `home/owner/...` oder Client-Projektpfade sollen im weltlesbaren Bucket nicht als Ordnerstruktur
        auftauchen; gleichzeitig müssen Publish & Unpublish exakt dasselbe Ziel treffen und parallele Jobs
        mit `frame_0001.png` dürfen sich nicht gegenseitig überschreiben.
        """
        rel = safe_relpath(remote_path)
        if rel == PUBLIC_ROOT:
            raise UnsafePathError("Kein Dateipfad innerhalb der Showcase-Wurzel angegeben.")
        if rel.startswith(PUBLIC_ROOT + "/"):
            return rel  # bereits ein expliziter Public-Pfad (z. B. pages/demo.html oder gallery/x.png)
        name = Path(rel).name
        if not name or PUBLIC_SECRET_NAME_RE.search(name):
            raise UnsafePathError(f"Dateiname nicht für Public-Freigabe erlaubt: {name!r}")
        h8 = hashlib.sha256(rel.encode("utf-8")).hexdigest()[:8]
        return f"{PUBLIC_ROOT}/gallery/{h8}_{name}"

    def set_public(self, remote_path: str, make_public: bool, actor: Actor | None = None) -> str:
        """Veröffentlicht eine Owner-Datei in den Public-Bucket bzw. entfernt sie wieder (Owner-only)."""
        act = actor or OWNER_ACTOR
        if not act.can_admin:
            raise AccessDeniedError("Nur Owner darf veröffentlichen / Owner-only.")
        rel = safe_relpath(remote_path)
        target_rel = self.public_target_for(rel)
        tgt = self._target(target_rel)
        if PUBLIC_SECRET_NAME_RE.search(tgt.key):
            raise UnsafePathError("Secret-/Schlüsseldateien dürfen nicht öffentlich freigegeben werden.")
        if make_public:
            if rel == target_rel:
                # Bereits im Public-Bucket abgelegt -> nur indexieren, kein Selbst-Kopiervorgang.
                got = local_root() / "publish" / Path(tgt.key).name
                if self.download_file(rel, got, actor=act) is None:
                    raise FileNotFoundError(f"Public-Datei nicht gefunden / Not found: {rel}")
            else:
                local_tmp = local_root() / "publish" / f"{hashlib.sha256(rel.encode()).hexdigest()[:8]}_{Path(rel).name}"
                got = self.download_file(rel, local_tmp, actor=act)
                if got is None:
                    raise FileNotFoundError(f"Quelle nicht gefunden / Not found: {remote_path}")
            uri = self.upload_file(got, target_rel, actor=act)
            if uri.startswith("local://"):
                raise RuntimeError(f"Public-Speicher nicht beschreibbar: {self.last_error or 'kein Mount/Token'}")
            got.unlink(missing_ok=True)
            return uri
        self._delete_target(tgt)
        self._public_index_remove([target_rel[len(PUBLIC_ROOT) + 1 :]])
        return target_rel

    def cleanup_public(
        self,
        prefix: str | None = "gallery/",
        older_than_hours: float = 0.0,
        confirm: bool = False,
        actor: Actor | None = None,
    ) -> dict[str, Any]:
        """Sichere Retention NUR im Public-Bucket (Agent/Owner): Standard = Dry-Run.

        Schutzregeln:
          * Nur erlaubte Unterpräfixe (`gallery/`, `pages/`, `uploads/`, `tmp/`, `agent/`, `btmp/`) ODER eine
            konkrete Datei darunter; niemals Bucket-Wurzel, `manifest.json`, `index.html` oder `steps/`.
          * Max. 200 Dateien pro Lauf, keine Symlinks, kein `..`, aktualisiert `public_index.json`.
        """
        act = actor or OWNER_ACTOR
        if not act.can_admin:
            raise AccessDeniedError("Public-Cleanup ist Owner/Agent-only.")
        # Nur `None` nutzt den sicheren Default `gallery/`; ein explizit geleertes Feld ("") ist die
        # (geschützte) Bucket-Wurzel und wird abgelehnt statt überraschend die Galerie zu leeren.
        raw = ("gallery/" if prefix is None else str(prefix)).strip()
        if raw == PUBLIC_ROOT:
            raw = ""
        elif raw.startswith(PUBLIC_ROOT + "/"):
            raw = raw[len(PUBLIC_ROOT) + 1 :]
        raw = raw.replace("\\", "/").lstrip("/")
        if not raw or raw in PUBLIC_PROTECTED_KEYS or any(raw == p.rstrip("/") or raw.startswith(p) for p in PUBLIC_PROTECTED_PREFIXES):
            raise UnsafePathError(
                f"Kern-Showcase (`manifest.json`, `index.html`, `steps/`) und Bucket-Wurzel sind geschützt; nutze z. B. `gallery/`."
            )
        norm_key = posixpath.normpath(raw)
        if norm_key == ".." or norm_key.startswith("../") or "\x00" in raw:
            raise UnsafePathError("Ungültiger Public-Prefix / traversal rejected.")
        is_dir_prefix = raw.endswith("/") or "." not in norm_key.rsplit("/", 1)[-1]
        key_prefix = norm_key.rstrip("/") + "/" if is_dir_prefix else norm_key
        if not any(key_prefix.startswith(p) for p in PUBLIC_CLEANABLE_PREFIXES):
            raise UnsafePathError(
                f"Prefix `{key_prefix}` außerhalb der aufräumbaren Public-Bereiche {list(PUBLIC_CLEANABLE_PREFIXES)}."
            )
        age_h = max(0.0, float(older_than_hours))
        cutoff = time.time() - age_h * 3600.0
        tgt = self._target(f"{PUBLIC_ROOT}/{key_prefix}" if is_dir_prefix else f"{PUBLIC_ROOT}/{key_prefix}")
        candidates = self._iter_target(tgt, recursive=True, max_items=600)
        doomed: list[dict[str, Any]] = []
        skipped_protected = 0
        for f in candidates:
            k = self._public_logical_key(tgt, str(f["key"]))
            if not (k.startswith(key_prefix) if is_dir_prefix else k == key_prefix):
                continue
            if k in PUBLIC_PROTECTED_KEYS or k == PUBLIC_INDEX_NAME or any(k.startswith(p) for p in PUBLIC_PROTECTED_PREFIXES):
                skipped_protected += 1
                continue
            if float(f.get("mtime", 0.0)) > cutoff:
                continue
            doomed.append({**f, "key": k})
            if len(doomed) >= 200:
                break

        removed, freed = 0, 0
        removed_keys: list[str] = []
        errors: list[str] = []
        if confirm:
            for f in doomed:
                k = str(f["key"])
                try:
                    if self._delete_target(self._target(f"{PUBLIC_ROOT}/{k}")):
                        removed += 1
                        freed += int(f.get("size", 0))
                        removed_keys.append(k)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{k}: {scrub(exc)}"[:160])
            if removed_keys:
                self._public_index_remove(removed_keys)
        return {
            "dry_run": not confirm,
            "bucket": tgt.bucket_id or None,
            "source": tgt.label,
            "prefix": f"{PUBLIC_ROOT}/{key_prefix}",
            "older_than_hours": age_h,
            "matched": len(doomed),
            "removed": removed,
            "freed_mb": round((freed if confirm else sum(int(f.get("size", 0)) for f in doomed)) / 1e6, 2),
            "protected_skipped": skipped_protected,
            "examples": [f"{PUBLIC_ROOT}/{f['key']}" for f in doomed[:8]],
            "errors": errors[:5],
        }

    # ------------------------------------------------------------------ retention & disk budget
    def cleanup_storage(
        self,
        keep_last: int | None = None,
        max_age_hours: float | None = None,
        include_bucket: bool = True,
        confirm: bool = False,
        actor: Actor | None = None,
    ) -> dict[str, Any]:
        """Retention für `/tmp/agent_work` sowie Bucket-`agent/` und `btmp/` Job-Ordner.

        Löscht NUR datumsbasierte Job-Ordner (`YYYYMMDD_HHMMSS_<kind>_<hex6>`), niemals laufende Jobs,
        niemals `home/`, `public_showcase_files/`, `backups/`, `tools/`, `modules/`, `bucket_rules/`.
        Ohne `confirm=True` läuft ein reiner Dry-Run.
        """
        act = actor or OWNER_ACTOR
        if not act.can_admin:
            raise AccessDeniedError("Cleanup ist Owner-only / Owner-only.")
        from taskmgr import active_job_dirs

        cfg = get_config()
        keep_last = cfg.retention_keep_last if keep_last is None else max(1, min(500, int(keep_last)))
        max_age_hours = cfg.retention_max_age_hours if max_age_hours is None else max(0.0, float(max_age_hours))
        active = active_job_dirs()
        active_names = {Path(p).name for p in active}
        active_paths = {str(Path(p).resolve()) for p in active}
        cutoff = time.time() - max_age_hours * 3600.0
        report: dict[str, Any] = {"dry_run": not confirm, "local": {}, "bucket": {}}

        def _plan(dirs: list[Path]) -> tuple[list[Path], int]:
            valid = [d for d in dirs if d.is_dir() and not d.is_symlink() and JOB_DIR_RE.match(d.name)]
            valid.sort(key=lambda p: p.stat().st_mtime, reverse=True)
            doomed: list[Path] = []
            freed = 0
            for idx, d in enumerate(valid):
                if d.name in active_names or str(d.resolve()) in active_paths:
                    continue
                if not (idx >= keep_last or d.stat().st_mtime < cutoff):
                    continue
                size = 0
                if confirm:
                    for r, _, fns in os.walk(d):
                        for fn in fns:
                            try:
                                size += (Path(r) / fn).stat().st_size
                            except OSError:
                                pass
                    shutil.rmtree(d, ignore_errors=True)
                    freed += size
                doomed.append(d)
            return doomed, freed

        local_dirs: list[Path] = []
        wroot = work_root()
        if wroot.is_dir():
            for child in wroot.iterdir():
                if JOB_DIR_RE.match(child.name):
                    local_dirs.append(child)  # Legacy flache Struktur
                elif child.is_dir() and not child.is_symlink():
                    local_dirs.extend(p for p in child.iterdir() if JOB_DIR_RE.match(p.name))
        l_doomed, l_bytes = _plan(local_dirs)
        report["local"] = {"removed_jobs": len(l_doomed), "freed_mb": round(l_bytes / 1e6, 2), "examples": [p.name for p in l_doomed[:5]]}

        if include_bucket and self.mount_active:
            b_count, b_bytes = 0, 0
            removed_prefixes: list[str] = []
            for root_name in ("agent", "btmp"):
                base = self._mount_file(root_name)
                if not base.is_dir():
                    continue
                subdirs = [p for p in base.iterdir() if p.is_dir() and not p.is_symlink()]
                # auch verschachtelte Kategorien wie agent/tasks/<job>/ unterstützen
                expanded: list[Path] = []
                for sd in subdirs:
                    if JOB_DIR_RE.match(sd.name):
                        expanded.append(sd)
                    else:
                        expanded.extend(p for p in sd.iterdir() if p.is_dir() and JOB_DIR_RE.match(p.name))
                d_list, f_bytes = _plan(expanded)
                b_count += len(d_list)
                b_bytes += f_bytes
                for d in d_list:
                    removed_prefixes.append(d.relative_to(mount_root().resolve()).as_posix() + "/")
            if confirm and removed_prefixes:
                self._index_remove_prefixes(removed_prefixes)
            report["bucket"] = {"removed_jobs": b_count, "freed_mb": round(b_bytes / 1e6, 2)}
        return report


def disk_free_info() -> dict[str, Any]:
    cfg = get_config()
    usage = shutil.disk_usage(cfg.work_dir if Path(cfg.work_dir).exists() else "/tmp")
    quota_bytes = cfg.space_disk_gb * (10**9) if cfg.space_disk_gb else None
    # Schon von uns belegtes /tmp gegen Quota rechnen, falls Overlay größer als Quota ist
    used_ours = 0
    try:
        wroot = work_root()
        if wroot.is_dir():
            for r, _, fns in os.walk(wroot):
                for fn in fns:
                    try:
                        used_ours += (Path(r) / fn).stat().st_size
                    except OSError:
                        pass
    except OSError:
        pass
    quota_remaining = max(0, quota_bytes - used_ours) if quota_bytes else usage.free
    eff_free = min(usage.free, quota_remaining)
    return {
        "tmp_free_gb": round(usage.free / 1e9, 2),
        "quota_gb": cfg.space_disk_gb,
        "agent_work_used_gb": round(used_ours / 1e9, 2),
        "effective_free_gb": round(eff_free / 1e9, 2),
    }


def ensure_free_space(min_free_gb: float | None = None) -> dict[str, Any]:
    """Freiplatz-Check vor Jobs; räumt bei Knappheit zuerst lokale alte Job-Ordner auf."""
    min_gb = get_config().min_free_gb if min_free_gb is None else float(min_free_gb)
    info = disk_free_info()
    if info["effective_free_gb"] < min_gb:
        get_store().cleanup_storage(keep_last=10, max_age_hours=6.0, include_bucket=False, confirm=True)
        info = disk_free_info()
    hard_min = max(1.0, min_gb * 0.4)
    if info["effective_free_gb"] < hard_min:
        raise RuntimeError(
            f"Zu wenig freier Speicher auf /tmp: {info['effective_free_gb']:.2f} GB frei "
            f"(Minimum {hard_min:.1f} GB). Bitte /cleanup_storage ausführen."
        )
    return info


def pin_owner_sub(owner_candidate_sub: str, presented_sub: str) -> str | None:
    """TOFU-Pinning der stabilen HF-OIDC `sub` in `bucket_rules/owner_identity.json` (atomar via O_EXCL).

    Warum: Usernames können auf Plattformen umbenannt/recycelt werden. Sobald ein Pin existiert, wird er
    NIE automatisch überschrieben – ein späterer Angreifer mit recyceltem Username scheitert an `sub`.
    """
    st = get_store()
    if not st.mount_active:
        return None
    pin_path = st._mount_file("bucket_rules/owner_identity.json")
    with LOCK:
        if pin_path.is_file():
            try:
                data = json.loads(pin_path.read_text("utf-8"))
                sub = str(data.get("sub") or "").strip()
                return sub or None
            except Exception:  # noqa: BLE001 – korrupte Pin-Datei niemals still überschreiben!
                log.error("owner_identity.json nicht lesbar – Auto-Pin deaktiviert (nutze AGENT_OWNER_SUB).")
                return ""
        if not owner_candidate_sub or owner_candidate_sub != presented_sub:
            return None
        payload = json.dumps(
            {
                "sub": presented_sub,
                "pinned_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "source": "hf-oidc-first-owner-login",
            },
            indent=2,
        ).encode("utf-8")
        pin_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(str(pin_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            log.info("Owner-OIDC-sub erfolgreich in bucket_rules/owner_identity.json gepinnt.")
            return presented_sub
        except FileExistsError:
            try:
                return str(json.loads(pin_path.read_text("utf-8")).get("sub") or "") or None
            except Exception:  # noqa: BLE001
                return ""


def get_store() -> HFStorage:
    global _STORE_SINGLETON
    if _STORE_SINGLETON is None:
        with LOCK:
            if _STORE_SINGLETON is None:
                _STORE_SINGLETON = HFStorage()
    return _STORE_SINGLETON
