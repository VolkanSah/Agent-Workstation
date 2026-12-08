---
title: Studio Core Prototype
emoji: 🧪
colorFrom: indigo
colorTo: purple
sdk: gradio
sdk_version: 6.33.0
python_version: '3.12'
app_file: app.py
pinned: false
license: agpl-3.0
hf_oauth: true
hf_oauth_scopes: [openid, profile]
short_description: Pure-Python core prototype for a multi-tenant agent workstation
---

# Studio Core Prototype

A **pure-Python core** for an agent workstation, wrapped in a deliberately thin
Gradio UI. This is the foundation prototype — not the finished platform.

The goal is a clean boundary:

```text
Gradio / CLI / MCP            adapters (thin, replaceable)
        │
StudioService                 application boundary
        │
Guardian → JobManager → Runner → Store
        │
SQLite + audit log + artifacts
```

The core has **no Gradio imports**. The UI only renders and forwards calls.

## What works

- Immutable `JobSpec` + `Principal`/`Role` domain model
- Guardian with explicit policy checks and a **hash-chained audit log**
- Audit chain verification (recomputes every hash and reports the first break)
- Job lifecycle: `submit → queued → running → succeeded / failed / stopped`
- Live job table with auto-refresh (Gradio `Timer`)
- Attach log and stop job (owner or own job)
- Read-only system panel; container-aware CPU/RAM limits on Linux (cgroups)
- SQLite persistence; jobs survive a restart (interrupted jobs are marked)
- Owner resolution: Space author via `SPACE_AUTHOR_NAME`; `STUDIO_OWNER_SUB`
  overrides it; TOFU fallback for non-Space deployments
- Guest limits: duration, steps, concurrency, global capacity
- CLI for local testing without Gradio
- Unit tests for domain, guardian, jobs, platform, adapter, and service

## What is simulated

- **Demo jobs only.** `DemoRunner` simulates progress; it never executes user
  code. This keeps the prototype safe on a public Space.
- No shell, no GPU, no Blender, no containers yet. The `Runner` interface is
  the seam where the Linux sandbox runner will plug in.

## Local quickstart

```bash
cd studio_v2
python -m pip install -r requirements.txt

# CLI (no UI):
python main.py --cli health
python main.py --cli submit --duration 3 --steps 3
python main.py --cli jobs
python main.py --cli attach <job_id>
python main.py --cli stop <job_id>
python main.py --cli audit
python main.py --cli verify

# Gradio UI (local owner mode):
# PowerShell: $env:STUDIO_DEV_OWNER="1"; python main.py
# Bash:       STUDIO_DEV_OWNER=1 python main.py
```

On Windows, the demo runner and SQLite work. Real isolation (cgroups, PGID,
containers) is Linux-only and will be tested on the server or WSL2.

## Tests

```bash
cd studio_v2
python -m unittest discover -s tests -v
```

## Deploy on Hugging Face Spaces

1. Create a new Gradio Space (Python 3.12).
2. Upload the contents of this folder (`app.py`, `requirements.txt`, `studio/`,
   `main.py`, `README.md`, `tests/`).
3. The Space author is owner automatically (`SPACE_AUTHOR_NAME`). For a shared
   Space, optionally set `STUDIO_OWNER_SUB` to your HF OIDC `sub` to override.
4. Open the direct `https://<owner>-<space>.hf.space` URL for OAuth.

The Space is CPU-only and runs simulated jobs. No GPU quota is used. See
[`docs/HF_DEPLOY.md`](docs/HF_DEPLOY.md) for the exact steps and troubleshooting.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `STUDIO_DATA_DIR` | temp dir `studio_v2` | SQLite, audit log, job logs |
| `STUDIO_DB_PATH` | `<data_dir>/studio.db` | SQLite database |
| `STUDIO_AUDIT_PATH` | `<data_dir>/audit.jsonl` | Hash-chained audit log |
| `STUDIO_RUNNER` | `demo` | Runner selection (only `demo` implemented) |
| `STUDIO_MAX_WORKERS` | `2` | Job worker threads (1–8) |
| `STUDIO_DEV_OWNER` | off | Treat every local caller as owner |
| `STUDIO_OWNER_SUB` | empty | Pin the owner HF `sub` |

The default data directory is ephemeral on a Space. Enable persistent storage
and set `STUDIO_DATA_DIR=/data` if jobs and the audit log must survive restarts.

No secrets are read by the prototype. There is nothing to leak in the repo.

## Security model (prototype)

- Roles are derived server-side from the HF OAuth profile (`sub`), never from
  client state.
- Guests see only their own jobs; the owner sees all jobs in the tenant and the
  audit tail.
- Every denial is audited without payloads.
- The audit log is append-only and hash-chained; each entry links to the
  previous hash.
- The UI never executes code. The demo runner only sleeps and emits progress.

**Not production-ready:** no container isolation, no real authentication for
agents, no metering, no rate limiting beyond the in-process limits, and the
audit store is local to one process.

## Relationship to the existing app

The current Gradio workstation in the repository root remains untouched. This
folder is a clean-room prototype of the core/service split. See
[`docs/EXTRACTION.md`](docs/EXTRACTION.md) for the mapping from the existing
`ui_*` handlers to the new service methods.

## Roadmap

1. **Runner seam:** `LinuxContainerRunner` (nsjail/bwrap + cgroups v2), hostile
   script tests, per-job user namespaces.
2. **JobSpec kinds:** shell, Blender, image/video, with accepted-parameter
   diagnostics before work starts.
3. **Agent API:** MCP/HTTP adapter with Ed25519-signed requests, per-agent
   principals and scopes.
4. **Scheduler:** queue, GPU leases, fairness per tenant, metering.
5. **Store:** move from SQLite to a server-grade store when multi-process.
6. **UI:** owner cockpit on HF; customer portal separately.

## License

AGPL-3.0, matching the existing project.
