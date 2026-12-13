# AGENTS.md – Space Briefing / Regeln für Agenten (DE / EN)
<!-- Updated: 2026-12-07 13:13 UTC (Repo-Template; Live-Werte stehen im Space-Export `/export_backup`) -->

Space: `<INPUT_SPACE_ID>` · Client: `agent_client.py` (34 APIs; `AGENT_SPACE_ID=<INPUT_SPACE_ID>`, Ed25519 lokal ODER `AGENT_OWNER_KEY=<INPUT_OWNER_KEY>`) · MCP: `mcp_server.py` (30 Tools)

## Harte Regeln / Hard Rules
1. **Keine GPU ohne explizite Freigabe / No GPU without explicit approval:**
   `/generate_image`, `/run_gpu` und `/blender_render` (Device != CPU) benötigen auf ZeroGPU
   `session_unlock=True` **UND** `confirm_gpu=True` (plus Server `AGENT_ALLOW_GPU != 0`). Vorher IMMER den Nutzer fragen!
   Modus: `runtime_mode="<AUTO_RUNTIME_MODE>"`. Standard ist **CPU** (`/run_cpu`, Blender `device="CPU"` mit `<AUTO_EFFECTIVE_CPUS>` Threads = 0 GPU-Kosten).
2. **Änderungen nur per Pull Request / Changes via PR only (Safe-Mode):**
   Niemals direkt auf `main` pushen und keinen Space-Restart auslösen (`create_commit(..., create_pr=True)`).
   Ohne explizites Code-Go des Nutzers wird nicht editiert.
3. **Rollen & Jeder Listener ist API / Roles & every listener is an API:**
   Owner = HF-OIDC `gr.OAuthProfile["sub"]` (gepinnt in `bucket_rules/owner_identity.json` oder `AGENT_OWNER_SUB`),
   lokale Ed25519-Signatur (`X-Agent-Signature` gegen `AGENT_APPROVER_PUBKEY`) oder optional `X-Agent-Owner-Key`.
   `request.username` ist bei HF-OAuth LEER – niemals nutzen! Rolle pro Aufruf frisch ableiten, nie aus `gr.State`.
   Shell, Modell-Laden, Settings, Cleanup & Publish sind Owner-only (außer explizitem `AGENT_GUEST_CAN_EXECUTE=1`).
   Showcase-Gäste dürfen NUR gecaptes Blender (`blender_demo` mit AST-Szenebau-Allowlist + Alias-Auflösung + Restricted Builtins);
   Gast-GPU nur mit HF-Login (eigene ZeroGPU-Quota des Gasts!). Ohne `AGENT_GUEST_CAN_EXECUTE=1` schreiben Gast-Demos **0 Bytes
   in Buckets**: Frames/ZIP/3D-Preview gehen nur flüchtig an den Browser; das Gast-Joblog ist ein lokaler Ring (≤20, ohne Fehlertext).
4. **Doppel-Bucket & Public-Schreibschutz / Dual bucket & public write guard:**
   `public_showcase_files/<key>` routet auf den dedizierten **weltlesbaren** Public-Bucket (`AGENT_PUBLIC_MOUNT_PATH=/public_files`,
   `<user>/public_showcase_files`; Fallback `<privat>/public_showcase_files/<key>` ohne zweiten Bucket).
   Schreiben/Veröffentlichen (`/publish_file` → `gallery/<sha8>_<name>`, max. `AGENT_PUBLIC_MAX_FILE_MB=64`, Secret-Dateinamen blockiert)
   und Säubern (`/cleanup_public`) NUR als Owner/Agent. Niemals Secrets, private Client-Pfade oder NSFW-Outputs veröffentlichen!
   Aufräumen immer erst Dry-Run: `/cleanup_storage` (privat `/tmp` + `agent/`/`btmp/`, rührt Public nie an) bzw.
   `/cleanup_public(prefix="gallery/", older_than_hours=0.0, confirm=False)` (`manifest.json`, `index.html`, `steps/` immer geschützt, max. 200/Lauf).
5. **API immer mit Keyword-Argumenten / Always use keyword args:**
   - **0 Parameter / zero-arg:** `/list_jobs`, `/sync_jobs`, `/reload_settings`, `/list_my_jobs` (kein `lang=` mitschicken!).
   - **UI-Grenzen / bounds:** `limit` 5–100 · `width/height` 256–2048 (64er) · `steps` 1–50 · `guidance` 0–15 (0,5er) ·
     `samples` 1–2048 · `resolution_pct` 10–200 (10er) · `timeout` 10–600 (10er) · `num_frames` 1–81 · `seed=-1` = Zufall.
   - **Gradio 6:** Dataframes kommen als Dict → Zeilen in `ret["data"]` auspacken.
6. **Dynamische Modelle (Bild & Video):**
   Keine Whitelist! `/inspect_model(model_id)` liest `model_index.json` (`_class_name`) + Gewichtsgrößen vom Hub.
   `/preload_model` lädt auf CPU (`run_mode=cold` beim ersten Mal, `warm` bei Cache-Hit, `hot` im Dedicated-VRAM); `/generate_image` erkennt
   Video-Pipelines (Wan etc.) automatisch und legt `.mp4` + Poster ab. Eigene `.safetensors`/LoRAs/Filter = Owner-only.
7. **Lokaler Worker / Private Keys niemals im Space:**
   Proposals für lokale Dateiänderungen laufen über `/propose_job` → lokales Diff-Review & Ed25519-Signatur →
   `/submit_signed_envelope` → lokaler Worker pollt `/poll_signed_job` (`AGENT_WORKER_TOKEN`) und verifiziert gegen `PUBKEY`.
   Der Space hält KEINEN Privkey. Keine Tokens/Secrets in Dateien, Backups, PRs, URLs oder Logs (`runtime_config.scrub()`).
8. **Kein OpenAI-Support / No OpenAI support:** Ausschließlich offene Standards (MCP + `gradio_client`).

## Geplante Architektur / Planned, NOT implemented
Der aktuelle interaktive Showcase samt Gast-Sandbox bleibt bis zu einem separaten geprüften Code-PR bestehen. Geplant: optionales root-level `showcase.py` als reine Public-Erklärung mit geprüften Bildern, tatsächlich öffentlichen Repo-Links und Clone-Anleitung; **keine Gast-Compute-Nutzung**. Ein Pure-Python-Jobkern (`JobSpec`/Submit/Snapshot/Stop/Result) soll Gradio als Auth-/UI-/Named-API-Adapter behalten; Docker-Auth separat planen. Offene Befunde: UI meldete 5 Samples, gespeicherter Job lief mit 2048 (Ursache unbestätigt); browserseitiger Stop unter Last und Gast-Dateibaum-403 benötigen Live-Reproduktion. **Nichts davon ist bereits umgebaut.** Details & PyFundaments-Bewertung: `docs/ROADMAP.md`.

## Hardware (Gesamt-Host vs. nutzbarer Container)
- Werte werden zur Laufzeit automatisch aus `cgroup` gelesen (`/health`, `/tm_snapshot`) – im Space-Backup (`/export_backup`) stehen hier die echten Live-Werte der Instanz.
- Modus: `<AUTO_RUNTIME_MODE>` (`zerogpu` | `dedicated-gpu` | `cpu`) · CPU: `<AUTO_CPU_MODEL>`
- **Nutzbar (Container):** `<AUTO_EFFECTIVE_CPUS>` vCPUs, `<AUTO_EFFECTIVE_RAM_GIB>` GiB RAM, Disk-Quota `<AUTO_DISK_QUOTA_GB>` GB
- **Gesamt-Host:** `<AUTO_HOST_THREADS>` Threads / `<AUTO_HOST_RAM_GIB>` GiB -> NIEMALS als Budget nutzen, solange `cgroup_limited=True`!
- RAM: **Heap (`anon`)** = App/Modelle · **Page-Cache (`file`)** = freigebbar (kein Modell-Leak!).
- Details: `docs/LIMITS.md` · Sicherheit: `docs/SECURITY.md` · Regeln: `docs/RULES.md` · Changelog: `CHANGELOG.md` · Client/MCP: `docs/MCP.md`

## Endpunkte / API Endpoints (34 APIs – alle CPU, außer markiert **GPU**)
- `/health`, `/tm_snapshot`, `/list_processes`, `/list_my_jobs`, `/attach_job`, `/stop_job`, `/kill_process` (CPU). UI-Stop-Button: Job-Zeile wählen → Confirm stop → Stop; außerhalb Queue, Actor/PGID bleiben serverseitig geprüft.
- `/inspect_model`, `/preload_model`, `/unload_models` (CPU, RAM-Guard + LRU, Unload meldet Heap vorher/nachher)
- `/generate_image` (**GPU**): dynamische Bild- & Video-Pipelines (FLUX/SDXL/Qwen/Wan/Single-File + LoRAs/Filter)
- `/install_blender` (CPU): SHA256-geprüft, Lock, `xz -T<cpus>`, atomarer Swap nach `/tmp/blender`
- `/blender_render` (CPU Default / **GPU** bei OPTIX): Live-Log, erzwingt Settings nach User-exec, sammelt User-Frames ein; Galerie erst nach fertigem Frame. Exit 0 + 0 Frames = Fehler, ZIP kann nur Skript enthalten (für CPU-Vorschau 8–32 Samples/1 Frame).
- `/run_cpu` (CPU) · `/run_gpu` (**GPU**): Prozessgruppen-Timeout (SIGTERM→SIGKILL), Delta-Sync
- `/list_files`, `/fetch_file`, `/list_tree`, `/publish_file`, `/list_jobs`, `/sync_jobs`, `/cleanup_storage`, `/cleanup_public`, `/showcase_content` (CPU)
- Mailbox: `/propose_job`, `/get_proposal`, `/submit_signed_envelope` (Owner) · `/poll_signed_job`, `/report_job_result` (`AGENT_WORKER_TOKEN`)
- `/save_settings`, `/reload_settings`, `/export_backup`, `/import_backup` (CPU, Owner-only für private Werte)

## Bucket-Layout / Storage & Language
- **Öffentlich (weltlesbar):** `public_showcase_files/<key>` → Mount `/public_files` bzw. `<user>/public_showcase_files` (Fallback `/data/public_showcase_files/`):
  `manifest.json`, `index.html` (statische Demo-Seite), `steps/` (Tutorial + Beispiel-Szene), `gallery/` (Publish-Ziele), `public_index.json`.
- **Privat (`/data`):** `home/owner/` · `home/users/<sub_hash>/` · `agent/` · `btmp/` · `logs/` · `modules/` (Checkpoints/LoRAs/Filter/`models.json`)
  · `bucket_rules/` (`index.json`, `owner_identity.json`, `retention.json`) · `dumps/` · `backups/<ts>/` · `docs/` · `tools/` (Blender-Cache) · `misc/`
- User: `<INPUT_HF_USER>` · Privat-Bucket: `<INPUT_BUCKET_ID>` · Public-Bucket: `<AUTO_PUBLIC_BUCKET_OR_FALLBACK>` · Dataset: `<AUTO_DATASET_REPO_OR_DISABLED>`
- Modell-Cache: `/tmp/hf_home` (nur bewusst abgelegte eigene Checkpoints/LoRAs/Filter in `modules/`).
- UI-Sprache: `language` = `auto` (Accept-Language), `de` oder `en`.
