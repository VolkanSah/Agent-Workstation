"""A transport boundary: derive actor from server-controlled context each call.

Gradio must inject OAuthProfile as a special parameter, not a component/input.
REST/MCP must supply independently verified actor resolvers, never request JSON.
"""
from __future__ import annotations
from collections.abc import Callable
from typing import Any
from .policy import Actor, Decision, Policy
from .session_audit import AccessAudit

class TransportGuard:
    def __init__(self, *, resolver: Callable[[Any], Actor | None],
                 policy: Policy, audit: AccessAudit):
        self._resolver, self._policy, self._audit = resolver, policy, audit

    def check(self, trusted_context: Any, action: str, *,
              job_owner: str | None = None, max_seconds: int = 0) -> Actor:
        try:
            actor = self._resolver(trusted_context)
        except Exception:
            actor = None
            decision = Decision(False, 'resolver_failed')
        else:
            decision = self._policy.authorize(actor, action,
                              job_owner=job_owner, max_seconds=max_seconds)
        self._audit.record(actor, action, decision)
        if not decision.allowed:
            raise PermissionError('access denied')
        assert isinstance(actor, Actor)
        return actor
