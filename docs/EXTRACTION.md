# Extraction Map: old Gradio app → new core

This is a planning map, not an automatic migration. The existing app in the
repository root stays untouched.

## Handlers → service methods

| Old handler(s) | New service method | Notes |
|---|---|---|
| `ui_health` | `health(principal)` | Role-filtered runtime info |
| `ui_list_my_jobs` | `list_jobs(principal)` | Actor/tenant filtered |
| `ui_attach_job` | `attach(principal, job_id)` | Log tail + snapshot |
| `ui_stop_job` | `stop(principal, job_id)` | Policy check in Guardian |
| `ui_tm_snapshot`, `ui_list_processes` | future `task_manager()` | Platform adapter (Linux cgroups) |
| `ui_inspect_model`, `ui_preload_model`, `ui_unload_models` | future `models.*` | Port behind a `ModelService` |
| `ui_generate_image` | future `jobs.submit(JobSpec(kind="image"))` | GPU lease + approval gate |
| `ui_blender_render`, `ui_install_blender` | future `jobs.submit(JobSpec(kind="blender"))` | Container runner |
| `ui_run_cpu`, `ui_run_gpu` | future `jobs.submit(JobSpec(kind="shell"))` | Container runner + quotas |
| `ui_list_files`, `ui_fetch_file`, `ui_list_tree` | future `storage.*` | Artifact store |
| `ui_publish_file`, `ui_cleanup_*` | future `storage.*` | Owner/agent policy |
| `ui_save_settings`, `ui_reload_settings` | future `settings.*` | Config boundary |
| `ui_export_backup`, `ui_import_backup` | future `backup.*` | Owner only |
| `ui_propose_job`, `ui_get_proposal`, `ui_submit_signed_envelope` | future `mailbox.*` | Local worker protocol |
| `ui_poll_signed_job`, `ui_report_job_result` | future `mailbox.*` | Worker token auth |
| `ui_showcase_content`, `ui_showcase_load_scene` | future `showcase.*` | Public read-only |

## What stays in the adapter

- `i18n.py`, `bind`, `render_*`, `i18n_components`, `_settings_values`
- Gradio component construction and layout
- `security_guard.guarded` (Gradio listener wrapper)
- Formatting of service results into widgets

## What moves into the core

- Domain types: `Principal`, `Role`, `JobSpec`, `JobRecord`, `JobStatus`
- Policy decisions and audit
- Job lifecycle, registry, persistence
- Runner interface and platform abstractions
- Settings/bootstrap (without Gradio)

## Migration order

1. Keep the old app running.
2. Port one vertical slice at a time behind `StudioService`.
3. Add the service-level tests first, then switch the Gradio handler.
4. Delete old code only after the new path is verified on the Space.
