"""Shared test helpers."""
from __future__ import annotations

import time
from pathlib import Path

from studio.config import Settings
from studio.domain import Principal
from studio.service import StudioService, bootstrap


def make_service(tmp: Path, owner_sub: str = "") -> StudioService:
    settings = Settings(
        app_name="studio-test",
        data_dir=tmp,
        db_path=tmp / "studio.db",
        audit_path=tmp / "audit.jsonl",
        runner="demo",
        max_workers=2,
        dev_owner=False,
        owner_sub=owner_sub,
    )
    return bootstrap(settings)


def wait_for(
    service: StudioService,
    principal: Principal,
    job_id: str,
    timeout: float = 8.0,
) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        jobs = service.list_jobs(principal)
        job = next((j for j in jobs if j["job_id"] == job_id), None)
        if job is not None and job["status"] not in ("queued", "running"):
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish within {timeout}s")
