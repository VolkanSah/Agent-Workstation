# Prototype security status

This repository is a simulated-job prototype with one bounded, opt-in ZeroGPU
diagnostic. It is **not** the old Quart/`fundaments/` hub and not the production
HF Studio Space. There is no shell, image generation, Blender, container runner,
Postgres, AES service, or MCP transport in this repository. Do not infer these
protections from older documentation.

- Owner authorization needs an explicitly pinned HF OAuth `sub` in
  `STUDIO_OWNER_SUB`. The local CLI is a developer tool; `STUDIO_DEV_OWNER`
  cannot grant owner privileges when running in a Space.
- Caller classes are explicit: **public viewer** (no OAuth profile, read-only),
  **guest** (logged-in HF user) and **owner** (pinned `sub`). Anonymous Gradio
  sessions are viewers; a session hash never grants job or GPU rights.
- Guest demo jobs require verified OAuth identity. The service checks tenant,
  actor, submit rate, per-actor job quota and role limits. The demo runner only
  sleeps and updates progress. This is **not a sandbox for untrusted Python**.
- GPU work is gated by three independent layers: (1) login, (2) a one-time
  owner-issued GO ticket bound to actor and action, with TTL, atomic consume and
  revoke, and (3) a per-actor GPU rate limit plus the 15-second probe cap. Ticket
  ids are capabilities and are never written to the audit log.
- Audit records are hash-chained, verified on restart, and avoid raw actor IDs
  and arbitrary request fields. They store the role class and `authenticated`
  flag. SHA-256 without an external anchor/key cannot resist a writer who can
  rewrite the whole audit file; default `/tmp` storage is ephemeral. Do not
  describe it as tamper-proof or billing evidence.
- Destructive repo wipe and direct HF force-push workflows are kept only as
  `.disabled` references. Use branch/PR review instead.

Before a public Space deployment: real Gradio/OAuth and direct API negative
checks, billing-grade ZeroGPU quota measurement, durable multi-process audit
anchor, guest GPU scoping, customer/agent scopes, dependency audit, and isolated
Linux runner testing. The existing Studio output contract (preview + ZIP
containing scene, snapshot and Blender file) must be preserved if those features
are migrated later.

Report vulnerabilities privately through the repository's GitHub Security
Advisories rather than a public issue.
