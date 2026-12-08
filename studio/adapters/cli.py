"""Command-line adapter for local testing without Gradio."""
from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Any

from ..domain import Principal, Role
from ..guardian import PolicyError
from ..service import StudioService


def _local_owner() -> Principal:
    return Principal(
        id="local-owner",
        role=Role.OWNER,
        display_name="Local owner",
        authenticated=False,
    )


def run_cli(service: StudioService, argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="studio", description="Studio Core prototype CLI"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("health", help="Show service health")

    p_submit = sub.add_parser("submit", help="Submit a demo job")
    p_submit.add_argument("--duration", type=float, default=5.0)
    p_submit.add_argument("--steps", type=int, default=5)

    sub.add_parser("jobs", help="List visible jobs")

    p_attach = sub.add_parser("attach", help="Show the job log")
    p_attach.add_argument("job_id")

    p_stop = sub.add_parser("stop", help="Stop a running job")
    p_stop.add_argument("job_id")

    p_audit = sub.add_parser("audit", help="Show the audit tail")
    p_audit.add_argument("--limit", type=int, default=20)

    sub.add_parser("verify", help="Verify the audit hash chain")

    p_wait = sub.add_parser("wait", help="Wait for a job to finish")
    p_wait.add_argument("job_id")
    p_wait.add_argument("--timeout", type=float, default=60.0)

    args = parser.parse_args(argv)
    principal = _local_owner()
    try:
        if args.command == "health":
            _print(service.health(principal))
        elif args.command == "submit":
            _print(service.submit_demo(principal, args.duration, args.steps))
        elif args.command == "jobs":
            _print(service.list_jobs(principal))
        elif args.command == "attach":
            _print(service.attach(principal, args.job_id))
        elif args.command == "stop":
            _print(service.stop(principal, args.job_id))
        elif args.command == "audit":
            _print(service.audit_tail(principal, args.limit))
        elif args.command == "verify":
            _print(service.verify_audit(principal))
        elif args.command == "wait":
            return _wait(service, principal, args.job_id, args.timeout)
    except PolicyError as exc:
        print(f"[DENIED] {exc}", file=sys.stderr)
        return 3
    return 0


def _wait(
    service: StudioService, principal: Principal, job_id: str, timeout: float
) -> int:
    deadline = time.time() + max(1.0, timeout)
    while time.time() < deadline:
        jobs = service.list_jobs(principal)
        job = next((j for j in jobs if j["job_id"] == job_id), None)
        if job is None:
            print("job not found", file=sys.stderr)
            return 2
        if job["status"] not in ("queued", "running"):
            _print(job)
            return 0
        time.sleep(0.25)
    print("timeout", file=sys.stderr)
    return 1


def _print(data: Any) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False, default=str))
