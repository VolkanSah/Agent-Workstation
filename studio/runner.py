"""Runner interface and the safe demo implementation.

The prototype never executes user code. ``DemoRunner`` simulates work so the
whole job lifecycle can be tested on a public Hugging Face Space.
"""
from __future__ import annotations

import threading
import time
from typing import Callable, Protocol

from .domain import JobRecord


class JobCancelled(Exception):
    """Raised by a runner when it observes a cancellation request."""


class Runner(Protocol):
    def run(
        self,
        record: JobRecord,
        emit: Callable[..., None],
        cancel: threading.Event,
    ) -> dict:
        """Run one job and return a JSON-safe result dict."""
        ...


class DemoRunner:
    """Simulates a job with progress updates. Safe on public Spaces."""

    def run(
        self,
        record: JobRecord,
        emit: Callable[..., None],
        cancel: threading.Event,
    ) -> dict:
        params = record.spec.params
        duration = float(params.get("duration_s", 5.0))
        steps = int(params.get("steps", 5))
        step_sleep = duration / max(1, steps)
        for step in range(1, steps + 1):
            if cancel.is_set():
                raise JobCancelled()
            time.sleep(step_sleep)
            emit(
                phase=f"step {step}/{steps}",
                pct=100.0 * step / steps,
                detail=f"demo step {step} of {steps}",
            )
        return {
            "ok": True,
            "summary": f"demo completed in {duration:.1f}s",
            "steps": steps,
        }


class SubprocessRunner:
    """Reserved for the Linux sandbox runner; intentionally not implemented."""

    def run(
        self,
        record: JobRecord,
        emit: Callable[..., None],
        cancel: threading.Event,
    ) -> dict:
        raise NotImplementedError(
            "The container runner is not part of this prototype."
        )
