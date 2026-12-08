"""Zentraler Handler-Guard für ALLE Gradio-Events (auch `api_name=False`!).

Warum: Gradio exponiert jeden Event-Listener als aufrufbare Queue-Funktion (`gradio_client` kann auch
versteckte Listener per fn_index aufrufen). Darum darf Sichtbarkeit niemals die einzige Schutzschicht sein.

Wichtig für Gradio 6:
- Generator-Handler (Live-Logs!) brauchen einen echten Generator-Wrapper (`yield from`), weil
  `functools.wraps` allein `inspect.isgeneratorfunction()` auf False setzen würde.
- Injizierte `profile` / `request` werden über `sig.bind_partial` gelesen, egal ob Gradio sie
  positional oder als Keyword übergibt. Die Original-Signatur bleibt erhalten, sodass Gradio
  beide Parameter weiterhin injiziert und NICHT im API-Schema exponiert.

Nutzung:
    @guarded("owner")        # nur Owner (OAuth sub-Pin / Ed25519 / optional Owner-Key)
    @guarded("exec")         # volle Ausführung (Owner; Gäste nur bei explizitem AGENT_GUEST_CAN_EXECUTE=1)
    @guarded("blender_demo") # Owner ODER Showcase-Gast-Demo (harte AST-/Budget-Caps in workers.py)
    @guarded("self_job")     # Attach/Kill nur auf eigene actor_id (zusätzliche Prüfung in jobregistry.py)
    @guarded("public")       # für jeden aufrufbar, liefert aber rollengefilterte Daten
"""
from __future__ import annotations

import functools
import inspect
from collections.abc import Callable
from typing import Any

from runtime_config import Actor, audit_denied, resolve_actor


def check_permission(actor: Actor, perm: str) -> tuple[bool, str]:
    if perm == "public":
        return True, "ok"
    if perm == "owner":
        return (True, "ok") if actor.can_admin else (False, "owner_only")
    if perm == "exec":
        return (True, "ok") if actor.can_execute else (False, "exec_owner_only")
    if perm == "blender_demo":
        if actor.can_execute or actor.can_demo_blender:
            return True, "ok"
        return False, "blender_demo_disabled"
    if perm == "self_job":
        # Feingranulare Prüfung (gehört die job_id wirklich diesem actor?) erfolgt in jobregistry.py
        return True, "ok"
    return False, "unknown_permission"


def guarded(
    perm: str = "public",
    on_deny: Callable[[str, Actor], Any] | None = None,
    api: str | None = None,
) -> Callable[[Any], Any]:
    """Prüft pro Aufruf frisch die Rolle; bei Verweigerung: payload-freies Audit + `on_deny`-Antwort.

    `api`: öffentlicher Gradio-`api_name` (für Ed25519-Signaturprüfung; Default: `fn.__name__` ohne `ui_`).
    UI-only-Listener ohne öffentlichen `api_name` sollten `api=""` setzen -> nur Browser-OAuth erlaubt.
    """

    def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
        sig = inspect.signature(fn)
        accepts_ctx = "_actor" in sig.parameters
        inferred = fn.__name__.removeprefix("ui_") if fn.__name__.startswith("ui_") else ""
        api_name = api if api is not None else inferred

        def _authorize(args: tuple[Any, ...], kwargs: dict[str, Any]) -> tuple[Actor, inspect.BoundArguments | None, str]:
            # Gradio 6.33 injiziert auch Default-Parameter positional: `_actor` kann schon in args
            # stehen. NIEMALS zusätzlich als kw übergeben (TypeError), und einen vom Client
            # gelieferten `_actor` NIEMALS als vertrauenswürdig übernehmen.
            try:
                bound = sig.bind_partial(*args, **kwargs)
            except TypeError:
                actor = resolve_actor(request=None, profile=None, api_name=api_name)
                audit_denied(api_name, actor, "invalid_arguments")
                return actor, None, "invalid_arguments"
            actor = resolve_actor(
                request=bound.arguments.get("request"), profile=bound.arguments.get("profile"), api_name=api_name
            )
            allowed, reason = check_permission(actor, perm)
            if not allowed:
                audit_denied(api_name, actor, reason)
                return actor, None, reason
            if accepts_ctx:
                bound.arguments["_actor"] = actor  # ersetzt positional ODER keyword; Signatur bleibt für Gradio erhalten
            return actor, bound, ""

        def _denied(reason: str, actor: Actor) -> Any:
            if on_deny is not None:
                return on_deny(reason, actor)
            raise PermissionError(f"[LOCKED] Zugriff verweigert / Access denied ({reason}).")

        if inspect.isgeneratorfunction(fn):
            @functools.wraps(fn)
            def gen_wrapper(*args: Any, **kwargs: Any):
                actor, bound, reason = _authorize(args, kwargs)
                if reason:
                    yield _denied(reason, actor)
                    return
                assert bound is not None
                yield from fn(*bound.args, **bound.kwargs)

            setattr(gen_wrapper, "_guard_perm", perm)
            setattr(gen_wrapper, "_api_name", api_name)
            return gen_wrapper

        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            actor, bound, reason = _authorize(args, kwargs)
            if reason:
                return _denied(reason, actor)
            assert bound is not None
            return fn(*bound.args, **bound.kwargs)

        setattr(wrapper, "_guard_perm", perm)
        setattr(wrapper, "_api_name", api_name)
        return wrapper

    return deco
