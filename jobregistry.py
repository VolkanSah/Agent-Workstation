"""Serverseitige Live-Job-Registry: verbindet Agent-Aufrufe (MCP/SDK) mit der Browser-UI.

Warum: Startet ein Agent einen Blender-Render oder Task über MCP, öffnet der Owner danach die Gradio-UI
in einer NEUEN Browser-Session. Ohne serverseitige Registry wäre der laufende Job in der UI unsichtbar
und nicht attach-/killbar. Da HF-OAuth-Owner und Agent-Auth beide `actor_id="owner"` ergeben, sieht der
verifizierte Owner im Browser genau seine laufenden Agent-Jobs – Gäste sehen ausschließlich ihre eigenen.

Datenschutz: Gehalten werden nur Metadaten + Pfade auf bereits gescrubbte Logdateien im RAM.
"""
from __future__ import annotations

import os
import signal
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from runtime_config import Actor, scrub

_LOCK = threading.RLock()
_JOBS: dict[str, "JobRecord"] = {}
MAX_FINISHED_KEEP = 60


@dataclass
class JobRecord:
    job_id: str
    actor_id: str
    kind: str
    title: str
    started_at: float
    status: str = "running"          # running | finished | error | stopped | timeout
    phase: str = "starting"
    pct: float | None = None
    detail: str = ""
    run_mode: str = "cold"           # cold | warm | hot | n/a
    pid: int | None = None
    pgid: int | None = None
    log_paths: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)
    ended_at: float | None = None


def register_job(
    job_id: str,
    actor: Actor,
    kind: str,
    title: str = "",
    log_paths: list[str] | None = None,
    run_mode: str = "n/a",
) -> JobRecord:
    rec = JobRecord(
        job_id=job_id,
        actor_id=actor.actor_id,
        kind=kind,
        title=scrub(title)[:160],
        started_at=time.time(),
        log_paths=list(log_paths or []),
        run_mode=run_mode,
    )
    with _LOCK:
        _JOBS[job_id] = rec
        _prune_locked()
    return rec


def update_job(
    job_id: str,
    *,
    phase: str | None = None,
    pct: float | None = None,
    detail: str | None = None,
    status: str | None = None,
    pid: int | None = None,
    pgid: int | None = None,
    run_mode: str | None = None,
    meta: dict[str, Any] | None = None,
) -> None:
    with _LOCK:
        rec = _JOBS.get(job_id)
        if rec is None:
            return
        if phase is not None:
            rec.phase = phase
        if pct is not None:
            rec.pct = max(0.0, min(100.0, float(pct)))
        if detail is not None:
            rec.detail = scrub(detail)[:200]
        if pid is not None:
            rec.pid = int(pid)
            try:
                rec.pgid = os.getpgid(int(pid))
            except (ProcessLookupError, PermissionError, OSError):
                rec.pgid = int(pid)
        if pgid is not None:
            rec.pgid = int(pgid)
        if run_mode is not None:
            rec.run_mode = run_mode
        if meta:
            rec.meta.update(meta)
        if status is not None:
            rec.status = status
            if status != "running" and rec.ended_at is None:
                rec.ended_at = time.time()


def _prune_locked() -> None:
    finished = [(k, r.ended_at or 0.0) for k, r in _JOBS.items() if r.status != "running"]
    if len(finished) > MAX_FINISHED_KEEP:
        finished.sort(key=lambda x: x[1])
        for k, _ in finished[: len(finished) - MAX_FINISHED_KEEP]:
            _JOBS.pop(k, None)


def _can_see(rec: JobRecord, actor: Actor) -> bool:
    # Jeder sieht NUR Jobs seiner eigenen Actor-Identität. Owner-Auth (OAuth oder Agent) teilt "owner".
    return rec.actor_id == actor.actor_id


def list_jobs_for(actor: Actor, include_finished: bool = True) -> list[dict[str, Any]]:
    now = time.time()
    with _LOCK:
        recs = [r for r in _JOBS.values() if _can_see(r, actor) and (include_finished or r.status == "running")]
    recs.sort(key=lambda r: (r.status != "running", -r.started_at))
    out: list[dict[str, Any]] = []
    for r in recs[:30]:
        end = r.ended_at or now
        out.append(
            {
                "job_id": r.job_id,
                "kind": r.kind,
                "title": r.title,
                "status": r.status,
                "phase": r.phase,
                "pct": r.pct,
                "detail": r.detail,
                "run_mode": r.run_mode,
                "elapsed_s": round(max(0.0, end - r.started_at), 1),
                "killable": bool(r.status == "running" and r.pgid),
            }
        )
    return out


def attach_job(job_id: str, actor: Actor, max_chars: int = 12000) -> dict[str, Any]:
    from workers import tail_file

    with _LOCK:
        rec = _JOBS.get(str(job_id))
        if rec is None or not _can_see(rec, actor):
            from runtime_config import audit_denied

            audit_denied("attach_job", actor, "foreign_or_unknown_job")
            return {"ok": False, "error": "[LOCKED] Job nicht gefunden oder gehört einer anderen Sitzung / not your job."}
        snapshot = {
            "job_id": rec.job_id,
            "kind": rec.kind,
            "title": rec.title,
            "status": rec.status,
            "phase": rec.phase,
            "pct": rec.pct,
            "detail": rec.detail,
            "run_mode": rec.run_mode,
            "pid": rec.pid,
            "elapsed_s": round(max(0.0, (rec.ended_at or time.time()) - rec.started_at), 1),
        }
        paths = list(rec.log_paths)
    log_text = "\n".join(tail_file(Path(p), max_chars=max_chars // max(1, len(paths))) for p in paths if p)
    return {"ok": True, "job": snapshot, "log": log_text[-max_chars:]}


def stop_job(job_id: str, actor: Actor) -> dict[str, Any]:
    """Beendet die Prozessgruppe eines EIGENEN laufenden Jobs (SIGTERM -> bis 5s -> SIGKILL)."""
    from runtime_config import audit_denied, get_config
    from workers import _await_group_not_running

    with _LOCK:
        rec = _JOBS.get(str(job_id))
        if rec is None or not _can_see(rec, actor):
            audit_denied("stop_job", actor, "foreign_or_unknown_job")
            return {"ok": False, "message": "[LOCKED] Job nicht gefunden oder gehört einer anderen Sitzung / not your job."}
        pgid = rec.pgid
        running = rec.status == "running"
        if not actor.is_owner and not get_config().showcase_active:
            audit_denied("stop_job", actor, "guest_stop_outside_showcase")
            return {"ok": False, "message": "[LOCKED] Nur eigene Showcase-Jobs oder Owner-Jobs stoppbar."}
    if not running or not pgid:
        return {"ok": False, "message": "[INFO] Job läuft nicht mehr oder hat keine Prozessgruppe."}
    own_pgrp = os.getpgrp()
    if int(pgid) == own_pgrp or int(pgid) <= 1:
        audit_denied("stop_job", actor, "protected_pgid")
        return {"ok": False, "message": "[PROTECTED] Ziel ist die Server-Prozessgruppe – Abbruch."}
    try:
        os.killpg(int(pgid), signal.SIGTERM)
    except ProcessLookupError:
        update_job(str(job_id), status="stopped")
        return {"ok": True, "message": f"[OK] Job {job_id} war bereits beendet."}
    except PermissionError:
        return {"ok": False, "message": f"[FEHLER] Keine Berechtigung für Prozessgruppe {pgid}."}
    if not _await_group_not_running(int(pgid), 5.0):
        try:
            os.killpg(int(pgid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        _await_group_not_running(int(pgid), 2.0)
    update_job(str(job_id), status="stopped", phase="stopped_by_user", detail="Vom User gestoppt / stopped by user")
    return {"ok": True, "message": f"[OK] Prozessgruppe von Job {job_id} gestoppt (SIGTERM/SIGKILL)."}


def active_count_for(actor: Actor) -> int:
    with _LOCK:
        return sum(1 for r in _JOBS.values() if r.status == "running" and _can_see(r, actor))
