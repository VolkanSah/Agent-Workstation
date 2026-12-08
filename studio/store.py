"""SQLite persistence for jobs and the owner pin.

SQLite keeps the prototype dependency-free while still surviving a restart.
A later version can swap this class for Postgres without touching the service.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from types import MappingProxyType
from typing import Any

from .domain import JobRecord, JobSpec, JobStatus


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY,
                    actor_id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    spec_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    phase TEXT NOT NULL,
                    pct REAL NOT NULL,
                    detail TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    started_at REAL,
                    ended_at REAL,
                    pid INTEGER,
                    log_path TEXT NOT NULL,
                    result_json TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )
            self._conn.commit()

    def save_job(self, record: JobRecord) -> None:
        spec = record.spec
        spec_json = json.dumps(
            {
                "kind": spec.kind,
                "params": dict(spec.params),
                "tenant_id": spec.tenant_id,
                "actor_id": spec.actor_id,
                "timeout_s": spec.timeout_s,
            },
            sort_keys=True,
        )
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO jobs (
                    job_id, actor_id, tenant_id, kind, spec_json, status, phase,
                    pct, detail, created_at, started_at, ended_at, pid, log_path,
                    result_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    status=excluded.status,
                    phase=excluded.phase,
                    pct=excluded.pct,
                    detail=excluded.detail,
                    started_at=excluded.started_at,
                    ended_at=excluded.ended_at,
                    pid=excluded.pid,
                    log_path=excluded.log_path,
                    result_json=excluded.result_json
                """,
                (
                    record.job_id,
                    spec.actor_id,
                    spec.tenant_id,
                    spec.kind,
                    spec_json,
                    record.status.value,
                    record.phase,
                    record.pct,
                    record.detail,
                    record.created_at,
                    record.started_at,
                    record.ended_at,
                    record.pid,
                    record.log_path,
                    json.dumps(record.result, sort_keys=True, default=str),
                ),
            )
            self._conn.commit()

    def load_jobs(self) -> list[JobRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM jobs ORDER BY created_at ASC"
            ).fetchall()
        out: list[JobRecord] = []
        for row in rows:
            data = json.loads(row["spec_json"])
            spec = JobSpec(
                kind=data["kind"],
                params=MappingProxyType(dict(data.get("params", {}))),
                tenant_id=data["tenant_id"],
                actor_id=data["actor_id"],
                timeout_s=float(data.get("timeout_s", 60.0)),
            )
            out.append(
                JobRecord(
                    job_id=row["job_id"],
                    spec=spec,
                    status=JobStatus(row["status"]),
                    phase=row["phase"],
                    pct=float(row["pct"]),
                    detail=row["detail"],
                    created_at=float(row["created_at"]),
                    started_at=row["started_at"],
                    ended_at=row["ended_at"],
                    pid=row["pid"],
                    log_path=row["log_path"],
                    result=json.loads(row["result_json"] or "{}"),
                )
            )
        return out

    def get_meta(self, key: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM meta WHERE key = ?", (key,)
            ).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO meta (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value
                """,
                (key, value),
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()
