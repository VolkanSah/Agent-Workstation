"""Job manager: queue, lifecycle, registry, and persistence."""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .domain import JobRecord, JobSpec, JobStatus, Principal, Role, new_job_id
from .guardian import Guardian, NotFound
from .runner import JobCancelled, Runner
from .store import Store


class JobManager:
    def __init__(
        self,
        store: Store,
        guardian: Guardian,
        runner: Runner,
        data_dir: Path,
        max_workers: int = 2,
    ):
        self.store = store
        self.guardian = guardian
        self.runner = runner
        self.data_dir = Path(data_dir)
        self._lock = threading.RLock()
        self._jobs: dict[str, JobRecord] = {}
        self._cancel: dict[str, threading.Event] = {}
        self._executor = ThreadPoolExecutor(
            max_workers=max(1, int(max_workers)),
            thread_name_prefix="studio-job",
        )
        self._load()

    # ------------------------------------------------------------------ state
    def _load(self) -> None:
        for rec in self.store.load_jobs():
            if rec.status in (JobStatus.QUEUED, JobStatus.RUNNING):
                rec.status = JobStatus.FAILED
                rec.phase = "interrupted"
                rec.detail = "Job was interrupted by a server restart."
                rec.ended_at = time.time()
                self.store.save_job(rec)
            self._jobs[rec.job_id] = rec

    def shutdown(self, wait: bool = True) -> None:
        self._executor.shutdown(wait=wait, cancel_futures=True)

    # ------------------------------------------------------------------ submit
    def submit(self, spec: JobSpec, principal: Principal) -> JobRecord:
        with self._lock:
            running_for_actor = sum(
                1
                for r in self._jobs.values()
                if r.spec.actor_id == principal.id
                and r.status in (JobStatus.QUEUED, JobStatus.RUNNING)
            )
            total_running = sum(
                1
                for r in self._jobs.values()
                if r.status in (JobStatus.QUEUED, JobStatus.RUNNING)
            )
            self.guardian.check_submit(
                principal, spec, running_for_actor, total_running
            )

            job_id = new_job_id()
            log_path = self.data_dir / "jobs" / job_id / "log.txt"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text("", encoding="utf-8")

            rec = JobRecord(job_id=job_id, spec=spec, log_path=str(log_path))
            self._jobs[job_id] = rec
            self._cancel[job_id] = threading.Event()
            self.store.save_job(rec)
            self.guardian.audit.record(
                "job_submitted", principal, job_id=job_id, kind=spec.kind
            )
            self._append_log(rec, f"[queued] {spec.kind} job {job_id}\n")

        self._executor.submit(self._run, job_id)
        return rec

    # ------------------------------------------------------------------ worker
    def _run(self, job_id: str) -> None:
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return
            rec.status = JobStatus.RUNNING
            rec.phase = "starting"
            rec.started_at = time.time()
            self.store.save_job(rec)
            cancel = self._cancel[job_id]

        self._append_log(rec, "[running]\n")
        try:
            result = self.runner.run(
                rec,
                lambda **kw: self._emit(job_id, **kw),
                cancel,
            )
            with self._lock:
                rec = self._jobs[job_id]
                if cancel.is_set() or rec.status is JobStatus.STOPPED:
                    rec.status = JobStatus.STOPPED
                    rec.phase = "stopped"
                    rec.detail = "Stopped by user."
                else:
                    rec.status = JobStatus.SUCCEEDED
                    rec.phase = "done"
                    rec.pct = 100.0
                    rec.detail = str(result.get("summary", "done"))[:200]
                    rec.result = result
                rec.ended_at = time.time()
                self.store.save_job(rec)
                self._append_log(rec, f"[{rec.status.value}] {rec.detail}\n")
                self.guardian.audit.record(
                    "job_finished",
                    Principal(id="system", role=Role.SYSTEM),
                    job_id=job_id,
                    status=rec.status.value,
                )
        except JobCancelled:
            with self._lock:
                rec = self._jobs[job_id]
                rec.status = JobStatus.STOPPED
                rec.phase = "stopped"
                rec.detail = "Stopped by user."
                rec.ended_at = time.time()
                self.store.save_job(rec)
                self._append_log(rec, "[stopped]\n")
        except Exception as exc:  # noqa: BLE001 - prototype boundary
            with self._lock:
                rec = self._jobs[job_id]
                rec.status = JobStatus.FAILED
                rec.phase = "error"
                rec.detail = str(exc)[:200]
                rec.ended_at = time.time()
                self.store.save_job(rec)
                self._append_log(rec, f"[failed] {exc}\n")

    def _emit(
        self,
        job_id: str,
        *,
        phase: str | None = None,
        pct: float | None = None,
        detail: str | None = None,
    ) -> None:
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None or rec.status is JobStatus.STOPPED:
                return
            if phase is not None:
                rec.phase = str(phase)[:120]
            if pct is not None:
                rec.pct = max(0.0, min(100.0, float(pct)))
            if detail is not None:
                rec.detail = str(detail)[:200]
            self.store.save_job(rec)
            self._append_log(rec, f"[{rec.phase}] {rec.pct:.0f}% {rec.detail}\n")

    def _append_log(self, rec: JobRecord, line: str) -> None:
        try:
            with open(rec.log_path, "a", encoding="utf-8") as fh:
                fh.write(line)
        except OSError:
            pass

    # ------------------------------------------------------------------ views
    def snapshot(
        self, principal: Principal, include_finished: bool = True
    ) -> list[dict[str, Any]]:
        with self._lock:
            records = [
                r
                for r in self._jobs.values()
                if self.guardian.can_view(principal, r)
                and (
                    include_finished
                    or r.status in (JobStatus.QUEUED, JobStatus.RUNNING)
                )
            ]
        records.sort(
            key=lambda r: (
                r.status not in (JobStatus.QUEUED, JobStatus.RUNNING),
                -r.created_at,
            )
        )
        return [r.public() for r in records[:50]]

    def attach(
        self, job_id: str, principal: Principal, max_chars: int = 12000
    ) -> dict[str, Any]:
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None or not self.guardian.can_view(principal, rec):
                self.guardian.audit.record(
                    "access_denied", principal, action="attach", job_id=job_id
                )
                raise NotFound("Job not found or not visible.")
            snapshot = rec.public()
            log_path = rec.log_path
        try:
            text = Path(log_path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        return {"ok": True, "job": snapshot, "log": text[-max_chars:]}

    def stop(self, job_id: str, principal: Principal) -> dict[str, Any]:
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None or not self.guardian.can_view(principal, rec):
                self.guardian.audit.record(
                    "access_denied", principal, action="stop", job_id=job_id
                )
                raise NotFound("Job not found or not visible.")
            if rec.status not in (JobStatus.QUEUED, JobStatus.RUNNING):
                return {"ok": False, "message": "Job is not running."}
            self._cancel[job_id].set()
            rec.status = JobStatus.STOPPED
            rec.phase = "stopping"
            rec.detail = "Stop requested by user."
            self.store.save_job(rec)
            self.guardian.audit.record(
                "job_stop_requested", principal, job_id=job_id
            )
        return {"ok": True, "message": f"Stop requested for {job_id}."}

    def counts(self) -> dict[str, int]:
        with self._lock:
            running = sum(
                1
                for r in self._jobs.values()
                if r.status in (JobStatus.QUEUED, JobStatus.RUNNING)
            )
            total = len(self._jobs)
        return {"running": running, "total": total}
