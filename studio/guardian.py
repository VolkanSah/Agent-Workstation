"""Guardian: policy decisions and a hash-chained audit log.

Policy is intentionally boring: explicit checks, no hidden state, no role
from the client. Every denial is audited without payloads.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .domain import JobRecord, JobSpec, Principal, Role


class PolicyError(Exception):
    """Base class for policy violations."""


class Forbidden(PolicyError):
    """The caller is known but not allowed."""


class NotFound(PolicyError):
    """The resource does not exist or is not visible to the caller."""


@dataclass(frozen=True)
class Limits:
    guest_max_duration_s: float = 15.0
    guest_max_steps: int = 10
    guest_max_concurrent: int = 2
    owner_max_duration_s: float = 300.0
    owner_max_steps: int = 100
    max_total_running: int = 8
    max_jobs_per_actor: int = 50


class AuditLog:
    """Append-only JSONL log with a SHA-256 chain.

    The prototype stores the chain in one file. A later version moves it to
    the store and exposes verification through the service.
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._seq = 0
        self._last_hash = ""
        self._load_tail()

    def _load_tail(self) -> None:
        if not self.path.exists():
            return
        try:
            with self.path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        entry = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    self._seq = max(self._seq, int(entry.get("seq", 0)))
                    self._last_hash = str(entry.get("hash", ""))
        except OSError:
            pass

    def record(self, event: str, principal: Principal, **details: Any) -> dict[str, Any]:
        with self._lock:
            self._seq += 1
            entry: dict[str, Any] = {
                "ts": time.time(),
                "seq": self._seq,
                "event": event,
                "actor_id": principal.id,
                "role": principal.role.value,
                "tenant_id": principal.tenant_id,
                "details": _safe_details(details),
                "prev": self._last_hash,
            }
            payload = json.dumps(
                entry, sort_keys=True, separators=(",", ":"), ensure_ascii=True
            )
            entry["hash"] = hashlib.sha256(payload.encode("utf-8")).hexdigest()
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, sort_keys=True, ensure_ascii=True) + "\n")
                fh.flush()
            self._last_hash = entry["hash"]
            return entry

    def tail(self, limit: int = 50) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        limit = max(1, min(int(limit), 500))
        lines = self.path.read_text(encoding="utf-8").splitlines()
        out: list[dict[str, Any]] = []
        for line in lines[-limit:]:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return out

    def verify(self) -> dict[str, Any]:
        """Recompute the hash chain and report the first broken entry."""
        with self._lock:
            if not self.path.exists():
                return {"ok": True, "entries": 0, "broken_at": None}
            previous = ""
            count = 0
            try:
                lines = self.path.read_text(encoding="utf-8").splitlines()
            except OSError:
                return {
                    "ok": False,
                    "entries": 0,
                    "broken_at": None,
                    "reason": "unreadable",
                }
            for line in lines:
                line = line.strip()
                if not line:
                    continue
                count += 1
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    return {
                        "ok": False,
                        "entries": count,
                        "broken_at": count,
                        "reason": "invalid_json",
                    }
                claimed = str(entry.pop("hash", ""))
                if str(entry.get("prev", "")) != previous:
                    return {
                        "ok": False,
                        "entries": count,
                        "broken_at": count,
                        "reason": "prev_mismatch",
                    }
                payload = json.dumps(
                    entry, sort_keys=True, separators=(",", ":"), ensure_ascii=True
                )
                expected = hashlib.sha256(payload.encode("utf-8")).hexdigest()
                if claimed != expected:
                    return {
                        "ok": False,
                        "entries": count,
                        "broken_at": count,
                        "reason": "hash_mismatch",
                    }
                previous = claimed
            return {"ok": True, "entries": count, "broken_at": None}


def _safe_details(details: dict[str, Any]) -> dict[str, Any]:
    """Keep only simple scalars; never log payloads or nested objects."""
    out: dict[str, Any] = {}
    for key, value in details.items():
        if isinstance(value, str):
            out[str(key)] = value[:200]
        elif isinstance(value, (int, float, bool)) or value is None:
            out[str(key)] = value
    return out


class Guardian:
    def __init__(self, audit: AuditLog, limits: Limits | None = None):
        self.audit = audit
        self.limits = limits or Limits()

    def check_submit(
        self,
        principal: Principal,
        spec: JobSpec,
        running_for_actor: int,
        total_running: int,
    ) -> None:
        if spec.tenant_id != principal.tenant_id:
            self._deny("submit", principal, "tenant_mismatch")
            raise Forbidden("Tenant mismatch.")
        if total_running >= self.limits.max_total_running:
            self._deny("submit", principal, "global_capacity")
            raise Forbidden("Platform is busy. Try again shortly.")

        duration = float(spec.params.get("duration_s", 0))
        steps = int(spec.params.get("steps", 0))

        if principal.role is Role.GUEST:
            if spec.kind != "demo":
                self._deny("submit", principal, "guest_kind")
                raise Forbidden("Guests can only run demo jobs.")
            if duration > self.limits.guest_max_duration_s:
                self._deny("submit", principal, "guest_duration")
                raise Forbidden(
                    f"Guest duration limit is {self.limits.guest_max_duration_s:.0f}s."
                )
            if steps > self.limits.guest_max_steps:
                self._deny("submit", principal, "guest_steps")
                raise Forbidden(
                    f"Guest step limit is {self.limits.guest_max_steps}."
                )
            if running_for_actor >= self.limits.guest_max_concurrent:
                self._deny("submit", principal, "guest_concurrency")
                raise Forbidden("Guest concurrency limit reached.")
        elif principal.role in (Role.OWNER, Role.AGENT):
            if duration > self.limits.owner_max_duration_s:
                self._deny("submit", principal, "owner_duration")
                raise Forbidden(
                    f"Owner duration limit is {self.limits.owner_max_duration_s:.0f}s."
                )
            if steps > self.limits.owner_max_steps:
                self._deny("submit", principal, "owner_steps")
                raise Forbidden(f"Owner step limit is {self.limits.owner_max_steps}.")
        else:
            self._deny("submit", principal, "unknown_role")
            raise Forbidden("Unknown role.")

    def can_view(self, principal: Principal, record: JobRecord) -> bool:
        if record.spec.tenant_id != principal.tenant_id:
            return False
        if principal.role in (Role.OWNER, Role.AGENT):
            return True
        return record.spec.actor_id == principal.id

    def can_stop(self, principal: Principal, record: JobRecord) -> bool:
        return self.can_view(principal, record)

    def can_view_audit(self, principal: Principal) -> bool:
        return principal.role in (Role.OWNER, Role.AGENT)

    def _deny(self, action: str, principal: Principal, reason: str) -> None:
        self.audit.record("access_denied", principal, action=action, reason=reason)
