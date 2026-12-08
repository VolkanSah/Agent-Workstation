"""Read-only owner monitor bridging the current Studio actor to the new core.

No worker/process control or GPU use. Legacy Studio guard must execute first.
"""
from __future__ import annotations
from typing import Any
from .policy import Actor as CoreActor, Policy, Role
from .session_audit import AccessAudit
from .transport_guard import TransportGuard

AUDIT = AccessAudit()
_GUARD = TransportGuard(
    resolver=lambda actor: CoreActor('owner', Role.OWNER, True)
      if getattr(actor, 'is_owner', False) and getattr(actor, 'can_admin', False)
      else CoreActor('visitor', Role.VISITOR, False),
    policy=Policy(), audit=AUDIT,
)

def owner_monitor(studio_actor: Any, *, jobs: list[dict[str, Any]],
                  audit_events: list[dict[str, Any]]) -> dict[str, Any]:
    _GUARD.check(studio_actor, 'admin.jobs.read')
    # Only immutable/copyable selected fields cross the bridge. No logs or paths.
    return {'jobs': [{key: job.get(key) for key in ('job_id','kind','status','phase')}
                     for job in jobs[:30]],
            'access_denied_recent': sum(event.get('event') == 'access_denied'
                                        for event in audit_events[-100:]),
            'hub_core_audit_recent': len(AUDIT.recent())}
