"""Opt-in function instrumentation with no argument, result or secret logging.

This is a building block, not a global security boundary. The bootstrap must call
configure() once with explicit validated settings before instrumented calls run.
"""
from __future__ import annotations

import asyncio
import functools
import inspect
import logging
import time
from typing import Any, Callable, TypeVar

F = TypeVar("F", bound=Callable[..., Any])
_logger = logging.getLogger("new_pyfun.trace")
_enabled = False


def configure(*, enabled: bool) -> None:
    global _enabled
    _enabled = enabled


def traced(func: F) -> F:
    """Record function name, completion status and elapsed time only.

    Exceptions are propagated unchanged. No stack trace is emitted here because
    exception messages or locals can contain secrets. Never decorate token readers
    without separately reviewing surrounding loggers.
    """
    if inspect.isgeneratorfunction(func) or inspect.isasyncgenfunction(func):
        raise TypeError("generator tracing requires consumption-aware instrumentation")
    name = f"{func.__module__}.{func.__qualname__}"
    if inspect.iscoroutinefunction(func):
        @functools.wraps(func)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            if not _enabled:
                return await func(*args, **kwargs)
            start = time.monotonic()
            try:
                result = await func(*args, **kwargs)
            except asyncio.CancelledError:
                _logger.info("function=%s status=cancelled elapsed_ms=%.1f", name, (time.monotonic() - start) * 1000)
                raise
            except BaseException:
                _logger.info("function=%s status=error elapsed_ms=%.1f", name, (time.monotonic() - start) * 1000)
                raise
            _logger.info("function=%s status=ok elapsed_ms=%.1f", name, (time.monotonic() - start) * 1000)
            return result
        return async_wrapper  # type: ignore[return-value]

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        if not _enabled:
            return func(*args, **kwargs)
        start = time.monotonic()
        try:
            result = func(*args, **kwargs)
        except BaseException:
            _logger.info("function=%s status=error elapsed_ms=%.1f", name, (time.monotonic() - start) * 1000)
            raise
        _logger.info("function=%s status=ok elapsed_ms=%.1f", name, (time.monotonic() - start) * 1000)
        return result
    return wrapper  # type: ignore[return-value]
