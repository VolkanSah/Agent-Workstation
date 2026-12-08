"""StudioService: the pure-Python application boundary.

Adapters (Gradio, CLI, later HTTP/MCP) call this class. It owns policy
enforcement, job lifecycle, persistence, and audit.
"""
from __future__ import annotations

from typing import Any

from .config import Settings, load_settings
from .domain import JobSpec, Principal
from .guardian import AuditLog, Forbidden, Guardian
from .jobs import JobManager
from .platform import platform_snapshot
from .runner import DemoRunner, Runner
from .store import Store


class StudioService:
    def __init__(
        self,
        settings: Settings,
        guardian: Guardian,
        jobs: JobManager,
        audit: AuditLog,
        store: Store,
    ):
        self.settings = settings
        self.guardian = guardian
        self.jobs = jobs
        self.audit = audit
        self.store = store

    # ------------------------------------------------------------------ health
    def health(self, principal: Principal) -> dict[str, Any]:
        counts = self.jobs.counts()
        return {
            "app": self.settings.app_name,
            "role": principal.role.value,
            "authenticated": principal.authenticated,
            "tenant_id": principal.tenant_id,
            "runner": self.settings.runner,
            "jobs_running": counts["running"],
            "jobs_total": counts["total"],
            "limits": {
                "guest_max_duration_s": self.guardian.limits.guest_max_duration_s,
                "guest_max_steps": self.guardian.limits.guest_max_steps,
                "guest_max_concurrent": self.guardian.limits.guest_max_concurrent,
                "max_total_running": self.guardian.limits.max_total_running,
            },
        }

    # ------------------------------------------------------------------ system
    def system_info(self, principal: Principal) -> dict[str, Any]:
        """Coarse, non-sensitive runtime facts for the UI."""
        return platform_snapshot()

    # ------------------------------------------------------------------- jobs
    def submit_demo(
        self, principal: Principal, duration_s: float, steps: int
    ) -> dict[str, Any]:
        spec = JobSpec.demo(duration_s, steps, principal)
        rec = self.jobs.submit(spec, principal)
        return {"ok": True, "job": rec.public()}

    def list_jobs(
        self, principal: Principal, include_finished: bool = True
    ) -> list[dict[str, Any]]:
        return self.jobs.snapshot(principal, include_finished=include_finished)

    def attach(self, principal: Principal, job_id: str) -> dict[str, Any]:
        return self.jobs.attach(job_id, principal)

    def stop(self, principal: Principal, job_id: str) -> dict[str, Any]:
        return self.jobs.stop(job_id, principal)

    # ------------------------------------------------------------------ audit
    def audit_tail(self, principal: Principal, limit: int = 50) -> list[dict[str, Any]]:
        if not self.guardian.can_view_audit(principal):
            self.guardian.audit.record(
                "access_denied", principal, action="audit"
            )
            raise Forbidden("Audit is owner-only.")
        return self.audit.tail(limit)

    def verify_audit(self, principal: Principal) -> dict[str, Any]:
        if not self.guardian.can_view_audit(principal):
            self.guardian.audit.record(
                "access_denied", principal, action="verify_audit"
            )
            raise Forbidden("Audit is owner-only.")
        return self.audit.verify()

    # ------------------------------------------------------------- owner pin
    def owner_pin(self) -> str | None:
        return self.store.get_meta("owner_sub")

    def owner_pin_source(self) -> str | None:
        return self.store.get_meta("owner_pin_source")

    def pin_owner(self, sub: str, source: str = "tofu") -> None:
        self.store.set_meta("owner_sub", sub)
        self.store.set_meta("owner_pin_source", source)

    # ------------------------------------------------------------------ close
    def close(self) -> None:
        self.jobs.shutdown(wait=True)
        self.store.close()


def bootstrap(settings: Settings | None = None) -> StudioService:
    settings = settings or load_settings()
    audit = AuditLog(settings.audit_path)
    guardian = Guardian(audit)
    store = Store(settings.db_path)
    runner: Runner = DemoRunner()
    jobs = JobManager(
        store,
        guardian,
        runner,
        settings.data_dir,
        max_workers=settings.max_workers,
    )
    return StudioService(settings, guardian, jobs, audit, store)
