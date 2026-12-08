"""Domain model: immutable principals, job specs, and job records.

This module is UI- and platform-agnostic. Nothing here imports Gradio,
touches the filesystem, or knows about Hugging Face.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any, Mapping


class Role(str, Enum):
    """Coarse roles for the prototype. Real RBAC arrives later."""

    OWNER = "owner"
    AGENT = "agent"
    GUEST = "guest"
    SYSTEM = "system"


@dataclass(frozen=True)
class Principal:
    """An authenticated or anonymous caller.

    ``id`` is stable for the lifetime of the caller (HF ``sub`` for owners,
    session hash for guests). ``role`` is always derived server-side.
    """

    id: str
    role: Role
    tenant_id: str = "default"
    display_name: str = ""
    authenticated: bool = False

    @property
    def is_owner(self) -> bool:
        return self.role is Role.OWNER

    @property
    def is_agent(self) -> bool:
        return self.role is Role.AGENT

    @property
    def can_manage(self) -> bool:
        return self.role in (Role.OWNER, Role.AGENT)


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    STOPPED = "stopped"
    TIMEOUT = "timeout"


@dataclass(frozen=True)
class JobSpec:
    """Immutable description of one job.

    The accepted values are frozen at submit time. This is the foundation for
    the later "show the accepted value before expensive work" invariant.
    """

    kind: str
    params: Mapping[str, Any]
    tenant_id: str
    actor_id: str
    timeout_s: float = 60.0

    @staticmethod
    def demo(
        duration_s: float,
        steps: int,
        principal: Principal,
        timeout_s: float | None = None,
    ) -> "JobSpec":
        duration = max(0.5, min(float(duration_s), 300.0))
        step_count = max(1, min(int(steps), 100))
        return JobSpec(
            kind="demo",
            params=MappingProxyType({"duration_s": duration, "steps": step_count}),
            tenant_id=principal.tenant_id,
            actor_id=principal.id,
            timeout_s=float(
                timeout_s if timeout_s is not None else max(10.0, duration + 15.0)
            ),
        )


@dataclass
class JobRecord:
    """Mutable runtime state for one job."""

    job_id: str
    spec: JobSpec
    status: JobStatus = JobStatus.QUEUED
    phase: str = "queued"
    pct: float = 0.0
    detail: str = ""
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    ended_at: float | None = None
    pid: int | None = None
    log_path: str = ""
    result: dict[str, Any] = field(default_factory=dict)

    @property
    def elapsed_s(self) -> float:
        end = self.ended_at or time.time()
        return max(0.0, end - self.created_at)

    def public(self) -> dict[str, Any]:
        """Role-filtered, JSON-safe view for adapters."""
        return {
            "job_id": self.job_id,
            "kind": self.spec.kind,
            "actor_id": self.spec.actor_id,
            "status": self.status.value,
            "phase": self.phase,
            "pct": round(self.pct, 1),
            "detail": self.detail,
            "elapsed_s": round(self.elapsed_s, 1),
            "killable": self.status in (JobStatus.QUEUED, JobStatus.RUNNING),
        }


def new_job_id() -> str:
    return uuid.uuid4().hex[:12]
