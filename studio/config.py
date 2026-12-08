"""Runtime configuration.

No secrets are read here. The prototype only needs paths and feature flags.
"""
from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(value, maximum))


@dataclass(frozen=True)
class Settings:
    app_name: str
    data_dir: Path
    db_path: Path
    audit_path: Path
    runner: str
    max_workers: int
    dev_owner: bool
    owner_sub: str

    @property
    def is_hf_space(self) -> bool:
        return bool(os.getenv("SPACE_ID") or os.getenv("SPACE_REPO_NAME"))


def load_settings() -> Settings:
    data_dir = Path(
        os.getenv("STUDIO_DATA_DIR", str(Path(tempfile.gettempdir()) / "studio_v2"))
    )
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        app_name=os.getenv("STUDIO_APP_NAME", "Studio Core Prototype"),
        data_dir=data_dir,
        db_path=Path(os.getenv("STUDIO_DB_PATH", str(data_dir / "studio.db"))),
        audit_path=Path(
            os.getenv("STUDIO_AUDIT_PATH", str(data_dir / "audit.jsonl"))
        ),
        runner=os.getenv("STUDIO_RUNNER", "demo").strip().lower(),
        max_workers=_env_int("STUDIO_MAX_WORKERS", 2, 1, 8),
        dev_owner=_env_bool("STUDIO_DEV_OWNER", False),
        owner_sub=os.getenv("STUDIO_OWNER_SUB", "").strip(),
    )
