"""Thin Gradio adapter.

The UI only renders and forwards calls. All policy and job logic lives in
``StudioService``. This file is the only place that imports Gradio.
"""
from __future__ import annotations

import os

import gradio as gr

from ..domain import Principal, Role
from ..guardian import PolicyError
from ..service import StudioService

JOB_HEADERS = ["Job", "Kind", "Status", "Phase", "%", "Elapsed", "Actor"]

ABOUT = """
### Studio Core Prototype

This is the **pure-Python core** prototype, wrapped in a thin Gradio UI.

- Jobs are **simulated demo jobs** — no shell, no GPU, no containers yet.
- The core (`studio/`) has no Gradio imports and is testable via CLI.
- Job state is persisted in SQLite; the audit log is hash-chained.
- Guests can submit demo jobs within small limits; the owner sees all jobs and the audit tail.

**Next steps:** real `JobSpec` kinds, the Linux container runner, metering, and MCP/HTTP adapters.
"""


def _profile_fields(profile: gr.OAuthProfile | None) -> tuple[str, str]:
    if not profile:
        return "", ""
    try:
        sub = str(profile.get("sub", "") or "")
        name = str(
            profile.get("preferred_username", "")
            or getattr(profile, "username", "")
            or ""
        )
    except Exception:
        sub, name = "", ""
    return sub, name


def resolve_principal(
    service: StudioService,
    profile: gr.OAuthProfile | None,
    request: gr.Request | None,
) -> Principal:
    sub, name = _profile_fields(profile)
    if sub:
        configured = service.settings.owner_sub
        pinned = service.owner_pin()
        author = os.getenv("SPACE_AUTHOR_NAME", "").strip().lower()
        if configured:
            is_owner = sub == configured
        elif author:
            # On a Space, the Space author is the owner. This is safer than
            # TOFU and works without a manual pin. A stale TOFU pin is
            # corrected the first time the author logs in.
            is_owner = bool(name) and name.strip().lower() == author
            if is_owner and pinned != sub:
                service.pin_owner(sub, source="space_author")
        elif pinned:
            is_owner = sub == pinned
        else:
            # TOFU fallback for non-Space deployments. Set STUDIO_OWNER_SUB
            # to lock this down before sharing a public Space.
            service.pin_owner(sub, source="tofu")
            is_owner = True
        if is_owner:
            return Principal(
                id=f"owner:{sub}",
                role=Role.OWNER,
                display_name=name or sub,
                authenticated=True,
            )
        return Principal(
            id=f"user:{sub}",
            role=Role.GUEST,
            display_name=name or sub,
            authenticated=True,
        )
    if service.settings.dev_owner:
        return Principal(
            id="local-owner",
            role=Role.OWNER,
            display_name="Local owner",
        )
    session = str(getattr(request, "session_hash", "") or "guest")[:16]
    return Principal(id=f"guest:{session}", role=Role.GUEST, display_name="Guest")


def _rows(jobs: list[dict]) -> list[list]:
    return [
        [
            j["job_id"],
            j["kind"],
            j["status"],
            j["phase"],
            f"{j['pct']:.0f}",
            f"{j['elapsed_s']:.1f}s",
            j["actor_id"],
        ]
        for j in jobs
    ]


def build_app(service: StudioService) -> gr.Blocks:
    with gr.Blocks(title=service.settings.app_name) as demo:
        gr.Markdown(f"# {service.settings.app_name}")
        gr.Markdown(
            "Pure-Python core prototype. **Demo jobs only** — no shell, no GPU, "
            "no containers. The Gradio layer is replaceable."
        )
        owner_warning = gr.Markdown("", visible=False)

        with gr.Row():
            # LoginButton triggers Gradio's mocked OAuth locally, which requires
            # a Hugging Face login on the dev machine. Only render it on a Space.
            if service.settings.is_hf_space:
                gr.LoginButton()
            status = gr.Markdown("")

        with gr.Tab("Jobs"):
            with gr.Row():
                duration = gr.Slider(
                    1, 30, value=5, step=1, label="Duration (seconds)"
                )
                steps = gr.Slider(1, 20, value=5, step=1, label="Steps")
                submit_btn = gr.Button("Submit demo job", variant="primary")
            submit_status = gr.Markdown("")

            jobs_table = gr.Dataframe(
                headers=JOB_HEADERS, value=[], interactive=False, wrap=False
            )

            with gr.Row():
                job_id = gr.Textbox(label="Job ID", scale=3)
                attach_btn = gr.Button("Attach log")
                refresh_btn = gr.Button("Refresh")
                confirm = gr.Checkbox(label="Confirm stop", scale=1)
                stop_btn = gr.Button("Stop", variant="stop")

            log = gr.Textbox(
                label="Job log", lines=16, max_lines=16, autoscroll=True
            )

            timer = gr.Timer(2.0, active=True)

        with gr.Tab("System"):
            gr.Markdown(
                "Read-only platform facts. On Linux the values respect the "
                "container's cgroup limits; on Windows they are host values."
            )
            system_btn = gr.Button("Refresh system")
            system_out = gr.JSON(label="System")

        with gr.Tab("Audit"):
            audit_col = gr.Column(visible=False)
            with audit_col:
                gr.Markdown("Hash-chained audit tail (owner only).")
                with gr.Row():
                    audit_btn = gr.Button("Refresh audit")
                    verify_btn = gr.Button("Verify chain")
                audit_out = gr.JSON(label="Audit entries")
                verify_out = gr.JSON(label="Chain verification")

        with gr.Tab("About"):
            gr.Markdown(ABOUT)

        # ---------------------------------------------------------------- load
        def on_load(
            profile: gr.OAuthProfile | None, request: gr.Request
        ):
            principal = resolve_principal(service, profile, request)
            info = service.health(principal)
            header = (
                f"**{principal.role.value}** · "
                f"{principal.display_name or principal.id} · "
                f"runner `{info['runner']}` · "
                f"jobs running `{info['jobs_running']}`"
            )
            audit_visible = principal.role in (Role.OWNER, Role.AGENT)

            warning = ""
            pinned = service.owner_pin()
            source = service.owner_pin_source()
            author = os.getenv("SPACE_AUTHOR_NAME", "").strip()
            if service.settings.is_hf_space and not service.settings.owner_sub:
                if (
                    principal.role is Role.OWNER
                    and pinned
                    and source == "tofu"
                ):
                    warning = (
                        "> **Owner pinned via first login (TOFU).** To lock "
                        "ownership explicitly, set the Space variable "
                        f"`STUDIO_OWNER_SUB={pinned}` and restart."
                    )
                elif not pinned and not author:
                    warning = (
                        "> **Owner not pinned yet.** The first authenticated "
                        "login becomes the owner. Set `STUDIO_OWNER_SUB` before "
                        "sharing this Space."
                    )
                elif not pinned and author and principal.role is not Role.OWNER:
                    warning = (
                        f"> **Owner is the Space author (`{author}`).** If this "
                        "Space belongs to an organization, set "
                        "`STUDIO_OWNER_SUB` to the owner's HF `sub`."
                    )

            return (
                header,
                gr.update(visible=audit_visible),
                gr.update(value=warning, visible=bool(warning)),
                service.system_info(principal),
            )

        demo.load(
            on_load,
            inputs=None,
            outputs=[status, audit_col, owner_warning, system_out],
            api_name=False,
        )

        def refresh_system(
            profile: gr.OAuthProfile | None, request: gr.Request
        ):
            principal = resolve_principal(service, profile, request)
            return service.system_info(principal)

        system_btn.click(
            refresh_system,
            inputs=None,
            outputs=[system_out],
            api_name=False,
        )

        # -------------------------------------------------------------- refresh
        def refresh(
            profile: gr.OAuthProfile | None, request: gr.Request
        ):
            principal = resolve_principal(service, profile, request)
            return _rows(service.list_jobs(principal))

        timer.tick(
            refresh,
            inputs=None,
            outputs=[jobs_table],
            api_name=False,
        )
        refresh_btn.click(
            refresh,
            inputs=None,
            outputs=[jobs_table],
            api_name=False,
        )

        # --------------------------------------------------------------- submit
        def submit_job(
            profile: gr.OAuthProfile | None,
            request: gr.Request,
            duration_s: float,
            step_count: int,
        ):
            principal = resolve_principal(service, profile, request)
            try:
                result = service.submit_demo(principal, duration_s, step_count)
                job = result["job"]
                return (
                    f"[OK] Job `{job['job_id']}` submitted "
                    f"({job['kind']}, {job['status']})."
                )
            except PolicyError as exc:
                return f"[DENIED] {exc}"

        submit_btn.click(
            submit_job,
            inputs=[duration, steps],
            outputs=[submit_status],
            api_name=False,
        )

        # --------------------------------------------------------------- attach
        def attach_job(
            profile: gr.OAuthProfile | None,
            request: gr.Request,
            job_id_value: str,
        ):
            principal = resolve_principal(service, profile, request)
            try:
                result = service.attach(principal, (job_id_value or "").strip())
                return result["log"] or "(empty log)"
            except PolicyError as exc:
                return f"[DENIED] {exc}"

        attach_btn.click(
            attach_job,
            inputs=[job_id],
            outputs=[log],
            api_name=False,
        )

        # ----------------------------------------------------------------- stop
        def stop_job(
            profile: gr.OAuthProfile | None,
            request: gr.Request,
            job_id_value: str,
            confirmed: bool,
        ):
            principal = resolve_principal(service, profile, request)
            if not confirmed:
                return "[HINT] Tick 'Confirm stop' first."
            try:
                result = service.stop(principal, (job_id_value or "").strip())
                return result.get("message", "done")
            except PolicyError as exc:
                return f"[DENIED] {exc}"

        stop_btn.click(
            stop_job,
            inputs=[job_id, confirm],
            outputs=[submit_status],
            api_name=False,
        )

        # ---------------------------------------------------------------- audit
        def load_audit(
            profile: gr.OAuthProfile | None, request: gr.Request
        ):
            principal = resolve_principal(service, profile, request)
            try:
                return service.audit_tail(principal, 50)
            except PolicyError as exc:
                return {"error": str(exc)}

        audit_btn.click(
            load_audit,
            inputs=None,
            outputs=[audit_out],
            api_name=False,
        )

        def verify_audit(
            profile: gr.OAuthProfile | None, request: gr.Request
        ):
            principal = resolve_principal(service, profile, request)
            try:
                return service.verify_audit(principal)
            except PolicyError as exc:
                return {"error": str(exc)}

        verify_btn.click(
            verify_audit,
            inputs=None,
            outputs=[verify_out],
            api_name=False,
        )

    demo.queue(max_size=64, default_concurrency_limit=4)
    return demo
