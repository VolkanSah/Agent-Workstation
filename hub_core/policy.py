"""Transport-neutral policy for a future Gradio, REST and MCP adapter.

A transport must supply a *verified* actor; untrusted request fields cannot mint
roles. Nothing here invokes a model, shell, filesystem or GPU.
"""
from __future__ import annotations
from dataclasses import dataclass
from enum import Enum
from typing import Callable


class Role(str, Enum):
    VISITOR = "visitor"
    CUSTOMER = "customer"
    OWNER = "owner"


@dataclass(frozen=True)
class Actor:
    actor_id: str
    role: Role
    verified: bool


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str


# Explicit read-only public surface. Do not route arbitrary tool names here.
_PUBLIC_READ = frozenset({"status.read", "metrics.public.read", "public_assets.read"})
_VISITOR_VERIFIED = _PUBLIC_READ | frozenset({"own_demo.list", "own_demo.stop"})
_CUSTOMER = _VISITOR_VERIFIED | frozenset({"own_job.list", "own_job.stop", "tool.cpu.request"})
_OWNER = _CUSTOMER | frozenset({"admin.jobs.read", "admin.job.stop", "tool.manage", "public_assets.publish"})


class Policy:
    def __init__(self, *, go_is_current: Callable[[str], bool] | None = None):
        # No go store configured means every resource-consuming operation is refused.
        self._go_is_current = go_is_current

    def authorize(self, actor: Actor | None, action: str, *, job_owner: str | None = None,
                  max_seconds: int = 0) -> Decision:
        if not isinstance(actor, Actor) or not actor.actor_id or not isinstance(actor.role, Role):
            return Decision(False, "identity_missing")
        if not action or action == "0":
            return Decision(False, "action_missing")
        # Public read is explicitly safe for an anonymous visitor, not for an arbitrary role.
        if not actor.verified and (actor.role != Role.VISITOR or action not in _PUBLIC_READ):
            return Decision(False, "identity_unverified")
        allowed = (_VISITOR_VERIFIED if actor.verified else _PUBLIC_READ) if actor.role == Role.VISITOR else _CUSTOMER if actor.role == Role.CUSTOMER else _OWNER
        if action not in allowed:
            return Decision(False, "not_permitted")
        if action in {"own_job.stop", "own_demo.stop"} and (not job_owner or job_owner != actor.actor_id):
            return Decision(False, "job_not_owned")
        if action in {"own_job.list", "own_demo.list"} and job_owner is not None and job_owner != actor.actor_id:
            return Decision(False, "job_not_owned")
        if action in {"own_job.stop", "admin.job.stop", "tool.cpu.request", "tool.manage", "public_assets.publish"}:
            if max_seconds <= 0 or self._go_is_current is None or not self._go_is_current(actor.actor_id):
                return Decision(False, "go_or_limit_missing")
        return Decision(True, "ok")
