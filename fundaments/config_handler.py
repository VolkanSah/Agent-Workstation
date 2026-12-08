"""Explicit configuration snapshot; no environment reads in fundaments.

The bootstrap alone resolves approved variable names. Passing arbitrary environment
mappings or the complete process environment into app modules is forbidden.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping


class ConfigurationError(ValueError):
    pass


@dataclass(frozen=True)
class BootConfig:
    mode: str
    host: str
    port: int
    owner_sub: str
    auth_token: str
    database_url: str | None
    debug_enabled: bool
    debug_level: str
    max_job_seconds: int
    max_parallel_jobs: int

    @classmethod
    def from_values(cls, values: Mapping[str, str]) -> "BootConfig":
        """Validate only explicitly named fields; never retain the source mapping."""
        def required(name: str) -> str:
            value = values.get(name, "").strip()
            if not value or value == "0":
                raise ConfigurationError(f"{name} must be set")
            return value

        def positive(name: str, maximum: int) -> int:
            raw = required(name)
            try:
                value = int(raw)
            except ValueError as exc:
                raise ConfigurationError(f"{name} must be an integer") from exc
            if not 1 <= value <= maximum:
                raise ConfigurationError(f"{name} out of range")
            return value

        mode = required("HUB_MODE")
        if mode not in {"local", "space"}:
            raise ConfigurationError("HUB_MODE invalid")
        host = required("HUB_HOST")
        # Validation only, no socket bind. Public binding is allowed only in space mode after the guard is complete.
        if host not in {"127.0.0.1", "0.0.0.0"}:  # nosec B104
            raise ConfigurationError("HUB_HOST invalid")
        if mode == "space" and host != "0.0.0.0":  # nosec B104
            raise ConfigurationError("space must bind on 0.0.0.0")
        token = values.get("HUB_AUTH_TOKEN", "").strip()
        if mode == "space" and len(token) < 32:
            raise ConfigurationError("HUB_AUTH_TOKEN required in space mode")
        if token and len(token) < 32:
            raise ConfigurationError("HUB_AUTH_TOKEN too short")
        if mode == "local" and host != "127.0.0.1":
            raise ConfigurationError("local mode must bind to loopback")
        debug = values.get("DEBUG_ENABLED", "0").strip()
        if debug not in {"0", "1"}:
            raise ConfigurationError("DEBUG_ENABLED invalid")
        level = values.get("DEBUG_LOG_LEVEL", "INFO").strip().upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
            raise ConfigurationError("DEBUG_LOG_LEVEL invalid")
        database_url = values.get("DATABASE_URL", "").strip() or None
        if database_url == "0":
            database_url = None
        return cls(
            mode=mode,
            host=host,
            port=positive("HUB_PORT", 65535),
            owner_sub=required("OWNER_SUB") if mode == "space" else values.get("OWNER_SUB", "").strip(),
            auth_token=token,
            database_url=database_url,
            debug_enabled=debug == "1",
            debug_level=level,
            max_job_seconds=positive("MAX_JOB_SECONDS", 86400),
            max_parallel_jobs=positive("MAX_PARALLEL_JOBS", 1024),
        )
