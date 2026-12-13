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

- Opt-in owner-only ZeroGPU backend diagnostic: a real tiny CUDA matrix operation,
  registered at startup with `@spaces.GPU(duration=15)`, never run automatically.
  This is **not** image generation and is **not** a permission to consume GPU quota.

- Immutable `JobSpec` + `Principal`/`Role` domain model
- Guardian with explicit policy checks and a **hash-chained audit log**
- Audit chain verification (recomputes every hash and reports the first break)
- Job lifecycle: `submit → queued → running → succeeded / failed / stopped`
- Live job table with auto-refresh (Gradio `Timer`)
- Attach log and stop job (owner or own job)
- Read-only system panel; container-aware CPU/RAM limits on Linux (cgroups)
- SQLite persistence; jobs survive a restart (interrupted jobs are marked)
- Owner resolution: pinned `STUDIO_OWNER_SUB` only; no username/TOFU fallback
- Three audit-visible caller classes: **public viewer** (anonymous, read-only),
  **guest** (logged in) and **owner** (pinned OAuth `sub`)
- One-time, short-lived **GO tickets** for expensive actions; owner-only issue,
  atomic consume, revoke, TTL, and no ticket id in the audit log
- GPU policy in three layers: login, owner GO ticket, per-actor rate limit
- Per-actor submit rate limit and job quota (in addition to duration, steps,
  concurrency and global capacity)
- CLI for local testing without Gradio
- Unit tests for domain, guardian, approvals, jobs, platform, adapter, and service

## Roles and the three GPU layers

| Caller | How identified | Rights |
|---|---|---|
| Public viewer | no OAuth profile | read-only showcase, system facts |
| Guest | any HF OAuth login except the pinned owner | simulated demo jobs within limits |
| Owner | OAuth `sub` equals `STUDIO_OWNER_SUB` | all jobs, audit, GO tickets, GPU tab |
| Agent | future signed service identity | reserved, not issued by the UI |

The audit log stores a pseudonymous `actor_hash`, the role class and an
`authenticated` flag — never the raw `sub`, session hash or ticket id.

GPU work is protected in three layers:

1. **Login** — anonymous viewers have no GPU rights. A future guest GPU path is
   designed to use the guest's own Hugging Face/ZeroGPU quota.
2. **Owner GO ticket + secrets** — one-time, TTL-bound, bound to one actor and
   one action, consumed atomically, revocable. No token or key is stored in the
   repo; the owner pin is provisioned as a Space secret. The probe is never
   started automatically.
3. **Limits** — per-actor GPU call rate limit, global concurrency, and a hard
   15-second cap for the diagnostic probe.

## What is simulated

- **Demo jobs only.** `DemoRunner` simulates progress; it never executes user
  code. This keeps the prototype safe on a public Space.
- No shell, no image-generation GPU job, no Blender, no containers yet. A separate
  bounded owner-only ZeroGPU diagnostic exists but is never invoked automatically. The `Runner` interface is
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
python main.py --cli go-issue --ttl 120
python main.py --cli go-list
python main.py --cli go-revoke <ticket_id>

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
3. Set `STUDIO_OWNER_SUB` to the owner HF OAuth `sub` before exposing the Space. Without it no OAuth user becomes owner.
4. Open the direct `https://<owner>-<space>.hf.space` URL for OAuth.

The Space runs simulated jobs and registers an optional ZeroGPU diagnostic.
Registration costs no GPU quota; invoking it requires owner login, a fresh GO
ticket and explicit confirmation. The Space must use **Gradio SDK**, not Docker.
See [`docs/HF_DEPLOY.md`](docs/HF_DEPLOY.md) for the exact steps and troubleshooting.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `STUDIO_DATA_DIR` | temp dir `studio_v2` | SQLite, audit log, job logs |
| `STUDIO_DB_PATH` | `<data_dir>/studio.db` | SQLite database |
| `STUDIO_AUDIT_PATH` | `<data_dir>/audit.jsonl` | Hash-chained audit log |
| `STUDIO_RUNNER` | `demo` | Runner selection (only `demo` implemented) |
| `STUDIO_MAX_WORKERS` | `2` | Job worker threads (1–8) |
| `STUDIO_DEV_OWNER` | off | Local-only dev helper; ignored in a hosted Space |
| `STUDIO_OWNER_SUB` | empty | Pin the owner HF `sub` |

The default data directory is ephemeral on a Space. Enable persistent storage
and set `STUDIO_DATA_DIR=/data` if jobs and the audit log must survive restarts.

`STUDIO_OWNER_SUB` is an identity pin, not a password, but it should still be
provisioned privately in Space settings/secrets and never printed in the UI.
No other secrets are read by the prototype.

## Security model (prototype)

- Roles are derived server-side from the HF OAuth profile (`sub`), never from
  client state. No login means public viewer, not a guest.
- Guests see only their own jobs; the owner sees all jobs in the tenant and the
  audit tail. Public viewers see no jobs.
- GPU actions require login, a one-time owner-issued GO ticket, confirmation and
  the per-actor GPU rate limit. Ticket ids are capabilities and are never logged.
- Every denial is audited without payloads; the role class (`viewer`, `guest`,
  `owner`, `agent`) and `authenticated` flag are explicit.
- The audit log is append-only and hash-chained; each entry links to the
  previous hash.
- The UI never executes code. The demo runner only sleeps and emits progress.

**Not production-ready:** no container isolation, no real agent authentication,
no durable multi-process audit anchor, no billing-grade quota measurement, and
the rate limits are per-process SQLite/in-memory guards. The GPU probe is a
diagnostic, not an image generator.

## Relationship to the existing app

This repository is the isolated core prototype. The existing HF Studio Space is a separate reference and is not overwritten by this local working copy. See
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
