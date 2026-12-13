"""Bounded, payload-free access audit; no tokens, IPs or raw actor IDs.

Derived from the Studio design, not a copy of its permissive fallback paths.
RAM only: durable, tamper-evident audit is still required before deployment.
"""
from __future__ import annotations
from collections import deque
from datetime import datetime, timezone
from hashlib import sha256
from threading import RLock
from .policy import Actor, Decision

_EVENTS = frozenset({'access_allowed', 'access_denied'})
_REASONS = frozenset({'ok','identity_missing','identity_unverified','action_missing',
                      'not_permitted','job_not_owned','go_or_limit_missing','invalid_arguments',
                      'resolver_failed'})
_ACTIONS = frozenset({'status.read','metrics.public.read','public_assets.read',
                      'own_demo.list','own_demo.stop','own_job.list','own_job.stop',
                      'tool.cpu.request','admin.jobs.read','admin.job.stop',
                      'tool.manage','public_assets.publish'})

class AccessAudit:
    def __init__(self, capacity: int = 500):
        if not 1 <= capacity <= 10000:
            raise ValueError('bounded audit capacity required')
        self._entries: deque[dict[str, str]] = deque(maxlen=capacity)
        self._lock = RLock()

    def record(self, actor: Actor | None, action: str, decision: Decision) -> None:
        # Unknown strings are never interpolated: user-controlled payload may be a secret.
        role = actor.role.value if isinstance(actor, Actor) and hasattr(actor.role, 'value') else 'unknown'
        entry = {'ts': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                 'event': 'access_allowed' if decision.allowed else 'access_denied',
                 'action': action if action in _ACTIONS else 'unknown',
                 'role': role if role in {'owner','customer','visitor'} else 'unknown',
                 'reason': decision.reason if decision.reason in _REASONS else 'unknown',
                 'actor_hash': sha256(actor.actor_id.encode()).hexdigest()[:12]
                    if isinstance(actor, Actor) and actor.actor_id else 'unknown'}
        with self._lock:
            self._entries.append(entry)

    def recent(self, limit: int = 100) -> list[dict[str, str]]:
        if limit < 0 or limit > 100:
            raise ValueError('audit read limit out of range')
        with self._lock:
            return [dict(item) for item in list(self._entries)[-limit:]] if limit else []
