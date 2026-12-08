"""Fail-closed bootstrap for the new hub (integration not enabled yet).

Only this module reads process environment. The copied app/app.py is not safe to
start until every transport uses the same authorization and job gate.
"""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Mapping

from fundaments.config_handler import BootConfig, ConfigurationError
from fundaments.trace import configure as configure_trace, traced

LOGGER = logging.getLogger("new_pyfun.bootstrap")
_ALLOWED = (
    "HUB_MODE", "HUB_HOST", "HUB_PORT", "HUB_AUTH_TOKEN", "OWNER_SUB",
    "DATABASE_URL", "DEBUG_ENABLED", "DEBUG_LOG_LEVEL", "MAX_JOB_SECONDS",
    "MAX_PARALLEL_JOBS",
)


@traced
def read_boot_values(*, local_env_file: Path | None = None) -> dict[str, str]:
    """Read only allowlisted names. Local file is explicit, never auto-discovered.

    On HF, set values through the platform secret configuration; do not use a
    local .env file. A process ENV value takes precedence over a local file.
    """
    file_values: Mapping[str, str | None] = {}
    if local_env_file is not None:
        if not local_env_file.is_file() or local_env_file.is_symlink():
            raise ConfigurationError("local env file missing or symlinked")
        if local_env_file.stat().st_mode & 0o077:
            raise ConfigurationError("local env file must be chmod 600")
        try:
            from dotenv import dotenv_values
        except ImportError as exc:
            raise ConfigurationError("python-dotenv required for local env file") from exc
        file_values = dotenv_values(local_env_file)
    return {key: str(os.environ.get(key) or file_values.get(key) or "") for key in _ALLOWED}


@traced
def initialize_config(values: Mapping[str, str]) -> BootConfig:
    """Build validated configuration without handing raw ENV to the app."""
    return BootConfig.from_values(values)


@traced
async def main(*, local_env_file: Path | None = None) -> None:
    values = read_boot_values(local_env_file=local_env_file)
    config = initialize_config(values)
    logging.basicConfig(
        level=getattr(logging, config.debug_level),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    configure_trace(enabled=config.debug_enabled)
    LOGGER.info("Bootstrap validated; mode=%s", config.mode)

    # Explicit stop: the copied app currently disables auth when the token is
    # absent and bypasses the future shared GO and resource policy. Neither a
    # successfully parsed config nor a present token makes it safe to expose.
    raise RuntimeError("Hub transport adapters are not secured yet; startup refused")


if __name__ == "__main__":
    # Local .env must be selected explicitly, not loaded in server mode.
    explicit = os.environ.get("NEW_PYFUN_LOCAL_ENV")
    asyncio.run(main(local_env_file=Path(explicit) if explicit else None))
