# Changelog

## 0.1.0 — 2026-12-08

- Initial pure-Python core prototype in `studio_v2/`.
- Domain model (`Principal`, `Role`, `JobSpec`, `JobRecord`, `JobStatus`).
- Guardian with explicit policy checks and a hash-chained JSONL audit log.
- Audit chain verification (`verify`) with tamper detection and a UI button.
- Job manager with queue, lifecycle, SQLite persistence, attach and stop.
- Safe `DemoRunner` (simulated jobs; no code execution).
- Read-only system panel with cgroup-aware CPU/RAM limits.
- Thin Gradio adapter with live job table, log attach, stop, system, and owner audit.
- CLI adapter for local testing without Gradio.
- Unit tests for domain, guardian, jobs, platform, adapter, and service.
- Extraction map from the existing Gradio handlers to the new service methods.
- HF Space deployment guide (`docs/HF_DEPLOY.md`) and owner-pin warning in the UI.
- Space author is resolved as owner via `SPACE_AUTHOR_NAME`; `STUDIO_OWNER_SUB`
  overrides it, with a TOFU fallback outside Spaces.
