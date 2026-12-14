# ⚠️ 
> **WIP: Gradio chains are being untangled.** This branch is currently broken and not ready for deployment. `Studio2027` remains the working reference. Use that branch until this rebuild is explicitly marked ready.

## DO NOT USE IT, HELP ME IT IS BETTER 😃



---
title: Agent Workstation + UI
emoji: 🔥
colorFrom: blue
colorTo: red
sdk: gradio
python_version: '3.12'
app_file: app.py
pinned: false
license: agpl-3.0
short_description: Just need Power for my agents with Ai Tools + so much :D
sdk_version: 6.33.0
hf_oauth: true
---

# 🛠️ Agent Workstation (DE / EN)

> PR #12 / Messung: Bildjobs geben CPU-Preload, CUDA-Transfer, Inferenz und sonstige Zeit **innerhalb des GPU-Aufrufs** getrennt als `phase_times` in der bestehenden Owner-Job-Metadatenantwort aus. Das ist **keine Hugging-Face-Abrechnung** und weder Quota-Debit noch Warteschlangenzeit. / Image job timings are diagnostic measurements, not billing evidence. No new GPU endpoint, model configuration, or duration change.


> PR #11 / Review: backend-owned ZeroGPU CUDA-emulation staging is **disabled by default**. Gradio only calls the backend and displays owner status. To experiment later, set `AGENT_STARTUP_CUDA_MODEL` to a reviewed public model repo ID in Space settings **only after separate approval**; it preloads CPU weights and stages CUDA emulation in the main module thread before building Blocks. Do not set it casually: startup may block, use RAM/disk, or fail back to existing CPU behavior. No GPU execution or quota change is part of this PR. / Backend-Vorbereitung ist standardmäßig AUS; keine Änderung an Secrets, Mounts oder laufenden Jobs durch den PR.


> PR #10 preview / Vorschau: A read-only owner monitor under the existing Gradio entry point bridges Studio's guarded actor to a small transport-neutral hub policy/audit core. No CPU job, GPU, stop, database or public write capability is migrated by this PR. / Die schreibenden Funktionen, GO-Rücknahme, Datenbank und Kundenrechte werden in diesem Schritt **nicht** umgestellt. The existing Studio UI remains the active app.

<!-- Docs updated: 2026-12-07 13:13 UTC -->

Bilingual (Deutsch/English) Gradio workstation on Hugging Face Spaces for **CPU-first** agent workflows,
with **fail-closed HF-OAuth security**, a **compact live Task Manager**, portable **Blender Cycles**,
**dynamic Diffusers image & video pipelines** (FLUX, SDXL, Qwen-Image, Wan, single-file `.safetensors` + LoRAs),
and a Linux-style **dual HF Bucket** layout: **private `/data`** + optional dedicated **public `/public_files`** for demo pages & showcase.

Designed for open standards (**`gradio_client` + MCP**): works with any MCP-compatible client, shell/web agents,
and custom automation – **no OpenAI support/adapters**, no hardcoded personal IDs, and **private signing keys stay local**.

📚 **Dokumentation / Docs:**
- [`CHANGELOG.md`](./CHANGELOG.md) – Versionshistorie mit Zeitstempeln / Timestamped history
- [`AGENTS.md`](./AGENTS.md) – Auto-generiertes Space-Briefing / Auto-generated live agent briefing
- [`docs/SECURITY.md`](./docs/SECURITY.md) – **Vertrauensgrenzen, OAuth-`sub`-Pinning, Ed25519 & lokaler Worker / Trust boundaries**
- [`docs/WEB_AGENT_PROMPT.md`](./docs/WEB_AGENT_PROMPT.md) – **Sitzungs-Startvorlage für Web-Agents / Session kickoff prompt**
- [`docs/MCP.md`](./docs/MCP.md) – Universeller Client (`agent_client.py`) & MCP-Setup (30 Tools)
- [`docs/LIMITS.md`](./docs/LIMITS.md) – Gemessene Limits, Heap vs. Page-Cache & Gast-Caps / Limits & guest caps
- [`docs/RULES.md`](./docs/RULES.md) – Agenten-Regelwerk / Agent ruleset
- [`docs/ROADMAP.md`](./docs/ROADMAP.md) – **IST/Befunde/offene Fragen/Plan** für Python-Backend, optionalen Public-Infobereich und Docker (nicht implementiert)

> **Platzhalter-Konvention / Placeholder convention:** `<INPUT_SPACE_ID>` (`<your-user>/<your-space>`),
> `<INPUT_HF_TOKEN>`, `<INPUT_OWNER_KEY>`, `<INPUT_APPROVER_PUBKEY>`, `<INPUT_BUCKET_ID>`, `<INPUT_LOCAL_REPO_PATH>`.

---

> **Plan, nicht aktueller Stand:** Der interaktive Showcase mit Gast-Compute existiert noch. Ein späterer PR soll ihn nach Review durch einen optionalen, rein erklärenden Public-Bereich (`showcase.py`) mit Bildern, öffentlichen Repo-Links und Clone-Anleitung ersetzen. Kein fremder Compute auf Owner-Quota. Die Diskrepanz „UI 5 Samples, Joblog 2048“ ist offen; aktueller Stand und sichere Migrations-Gates: [`docs/ROADMAP.md`](./docs/ROADMAP.md).

## 🇩🇪 Deutsch

### Highlights
- **Fail-closed Sicherheit von Grund auf:**
  - Einmaliger Env-Bootstrap → App-Secrets werden aus `os.environ` gelöscht; Kindprozesse bekommen eine strikte Allowlist-Env (0 Secrets).
  - Initiale Gradio-`/config` enthält **keine** privaten Werte; erst nach serverseitiger `gr.OAuthProfile`-Verifikation beim Seitenaufruf werden Owner-Tools eingeblendet.
  - **Jeder** Event-Listener (auch `api_name=False`) prüft die Rolle pro Aufruf frisch – niemals aus `gr.State`.
  - Owner-Erkennung über die stabile HF-OIDC-**`sub`** (TOFU-Pinning in `bucket_rules/owner_identity.json` oder `AGENT_OWNER_SUB`) → sicher gegen Username-Umbenennung/-Recycling.
- **Lokale Signaturen statt Schlüssel im Space:** Agenten signieren Requests lokal per **Ed25519** (Space kennt nur `AGENT_APPROVER_PUBKEY`). Für lokale Dateiänderungen auf deinem Rechner dient der Space als reine **Proposal-Mailbox** – dein `PRIVKEY` bleibt lokal im Approval-Tool. Details: [`docs/SECURITY.md`](./docs/SECURITY.md).
- **Dynamische Modelle ohne Whitelist (Bild & Video):** Sag deinem Agenten einfach „lade FLUX / Wan / Qwen-Image / Checkpoint X“. `/inspect_model` liest `model_index.json` + Gewichtsgrößen vom Hub, prüft Container-RAM und lädt auf CPU (0 GPU-Sekunden). Jeder Lauf meldet **`cold` / `warm` / `hot`** inkl. Lade-, Transfer- und Inferenzzeit. Eigene `.safetensors`, LoRAs (Stacking mit `scale`) und Filter sind strikt Owner-only.
- **Schmaler Header & ehrlicher Task-Manager:** 1-Zeilen-Sticky-Header mit `LoginButton` + kompaktem `DE | EN`-Switch. CPU/RAM-Balken nur einmal im Task-Manager; **Heap (`anon`)** getrennt von freigebarem **Page-Cache (`file`)**; `<1%` statt `0%`. Auto-Refresh ab Start an (3 s, Slider 1–60 s), Kategorien `System · App · Tools/Tasks · AI/Modelle`, PSS statt RSS, `hf-mount` geschützt.
- **Job-Not-Aus:** Im Task-Manager eine Zeile unter „Meine Jobs“ auswählen (Job-ID erscheint im Feld), „Confirm stop“ anhaken und „Stop Job“ klicken. Der Button läuft außerhalb der Gradio-Queue und prüft serverseitig weiterhin Actor + PGID; das kurze orange Blinken beim Task-Runner-Log ist nur die normale Live-/Queue-Anzeige.
- **Agent ↔ Browser verbinden:** Laufende Agent-Jobs (MCP/SDK) erscheinen dank serverseitiger Job-Registry in deiner Browser-Sitzung → **Live-Log attachieren** & **Prozessgruppe stoppen**.
- **Echte Doppel-Bucket-Trennung & Showcase (abschaltbar):** Virtuelle Pfade `public_showcase_files/<key>` landen – sofern gemountet – direkt im **öffentlichen Demo-Bucket `/public_files`** (`<user>/public_showcase_files`: `index.html` Demo-Seite, `manifest.json`, `steps/`, `gallery/`, `public_index.json`); ohne zweiten Bucket greift der Präfix-Fallback im privaten Bucket. **Schreiben & Löschen im Public-Bucket nur über Owner-geguardete App-Endpunkte** (`/publish_file`, `/cleanup_public` mit Dry-Run-Default & geschütztem Kern-Tutorial – Agent mit Owner-Key/Ed25519 darf säubern). Tutorial-Tab ganz rechts; Gäste rendern eine hart gecapte Blender-Demo (**AST-Szenebau-Allowlist + Alias-Auflösung + Restricted Builtins**), GPU nur mit HF-Login auf **eigener ZeroGPU-Quota des Gasts**.
- **Blender-Ergebnis im Browser:** Die Galerie erscheint erst nach gespeichertem Frame; CPU bei 2048 Samples kann viele Minuten dauern. Für einen schnellen Funktionstest 8–32 Samples/1 Frame wählen. Ein 1-KB-ZIP ohne Frames ist **kein** erfolgreiches Bild; die UI meldet künftig `[FEHLER] Kein Frame` und behält die Statuszeile auch bei langen Logs.
- **Blender & Prozesse ohne Leaks:** SHA256-geprüfter Multithread-Installer (`xz -T<cpus>`, atomarer Swap); Prozessgruppen-Timeout (`SIGTERM → 5 s → SIGKILL` inkl. Enkelprozesse) mit Teil-Logs; Blender erzwingt Settings **nach** User-`exec` und sammelt selbst gerenderte Bilder ein statt doppelt zu rendern.
- **Dauerhafte Arbeitskopie & Delta-Sync:** Skript, Log, Metadaten und Einzel-Outputs landen sofort im Bucket; Workspaces synchronisieren nur geänderte Dateien (`outputs_delta.zip` + `bucket_rules/index.json`).

### Schnellstart (eigener Space / Duplicate)
1. **Space duplizieren** (SDK `Gradio`, Python `3.12`) → `<INPUT_SPACE_ID>` = `<dein-user>/<dein-space>`.
2. **Buckets mounten:** *Settings → Storage (Buckets)* → Read & Write → einmal **Factory reboot**:
   - **Privater Bucket** (`<dein-user>/<dein-space>`) → **`/data`** (Owner-Daten, Jobs, Logs, `modules/`, Backups).
   - **Optional: öffentlicher Demo-Bucket** (`<dein-user>/public_showcase_files`, Sichtbarkeit *public*) → **`/public_files`** (Tutorial, statische Demo-Seite `index.html`, Galerie). Ohne ihn nutzt die App automatisch `/data/public_showcase_files/`.
3. **Secrets setzen** (*Settings → Variables and secrets*), zuerst sicher im Dev-/Privatbetrieb:
   - `AGENT_HF_TOKEN` = `<INPUT_HF_TOKEN>` (Fine-grained Token **nur** mit Read/Write auf Space + Bucket [+ optional Dataset]; **0 Billing**, 0 globale Rechte).
   - `SPACE_DEBUG_MODE=dev` (oder `true` für Chef-Ansicht ohne Rohdaten; `false` = Showcase).
   - `AGENT_ALLOW_GPU=0` solange du keine GPU-Tests freigibst.
   - Optional: `AGENT_APPROVER_PUBKEY` (Base64 Ed25519 Public Key für lokal signierte Agent-Calls) **oder** `AGENT_OWNER_KEY` (zufälliges, jederzeit rotierbares Owner-Passwort).
4. **Erster Owner-Login im Browser:** Öffne die **direkte `https://<owner>-<space>.hf.space`-URL** (im HF-iFrame blockieren Browser oft Third-Party-OAuth-Cookies!) → *Sign in with Hugging Face* → deine OIDC-`sub` wird einmalig in `bucket_rules/owner_identity.json` gepinnt.
5. **Agenten anbinden:** [`docs/MCP.md`](./docs/MCP.md) (MCP/CLI) oder [`docs/WEB_AGENT_PROMPT.md`](./docs/WEB_AGENT_PROMPT.md) (Web-Agenten).

### Secrets & Variablen (Referenz)
| Name | Typ | Default / Fail-closed | Wirkung |
|---|---|---|---|
| `AGENT_HF_TOKEN` | Secret | — | Scoped HF-Token; erkennt Bucket & Dataset automatisch über `whoami()` |
| `AGENT_APPROVER_PUBKEY` | Variable/Secret | leer (aus) | **Öffentlicher** Ed25519-Key → erlaubt lokal signierte Owner-Agent-Requests (empfohlen) |
| `AGENT_OWNER_KEY` | Secret | leer (aus) | Optionaler rotierbarer Owner-Key (`X-Agent-Owner-Key`) für einfache Agent-Setups |
| `AGENT_OWNER_SUB` | Secret/Variable | leer (TOFU-Pin) | Harte Vorgabe der HF-OIDC-`sub` des Owners (überschreibt Auto-Pinning) |
| `SPACE_DEBUG_MODE` | Variable/Secret | `false` | `false` = Showcase/fail-closed · `true` = Owner-Vollansicht · `dev` = + Rohwerte/Traces/Audit |
| `SHOW_USER_INSTANCE_IN_UI` | Variable/Secret | folgt `SPACE_DEBUG_MODE` | `false` = 0 Instanzdaten in UI **und** API (auch für Owner beim Screensharen) · `true` = Owner-Tabelle |
| `SHOWCASE_MODE` | Variable | `auto` | `auto` (an bei `SPACE_DEBUG_MODE=false`) · `true` · `false` |
| `AGENT_GUEST_BLENDER_DEMO` | Variable | `1` | `0` schaltet Gast-Blender im Showcase komplett ab |
| `AGENT_GUEST_ANON_CPU_DEMO` | Variable | `1` | `0` verlangt HF-Login auch für die Mini-CPU-Demo |
| `AGENT_GUEST_CAN_EXECUTE` | Variable | `0` | **Nie leichtfertig auf `1` setzen:** würde eingeloggten Gästen Shell/Modelle erlauben |
| `AGENT_ALLOW_GPU` | Variable/Secret | `1` | `0` = harter serverseitiger GPU-Stopp |
| `AGENT_WORKER_TOKEN` | Secret | leer (aus) | Bearer-Token für deinen lokalen Worker (`/poll_signed_job`, `/report_job_result`) |
| `AGENT_DATASET_REPO_OVERRIDE` | Variable | leer (Auto) | `<user>/<dataset>` oder `none` (ersetzt früheres `HF_DATASET_REPO`) |
| `HF_BUCKET_ID` | Variable | Auto (`whoami` ohne Public-Buckets → `HF_SPACE_ID`) | Optionaler Override für den **privaten** Bucket |
| `AGENT_PUBLIC_MOUNT_PATH` | Variable | `/public_files` | Mountpunkt des dedizierten Public-Buckets |
| `AGENT_PUBLIC_BUCKET_ID` | Variable | Auto (`<user>/public_showcase_files` aus Token-Scopes) | Optionaler Public-Bucket-Override (App ändert nie Bucket-Sichtbarkeit) |
| `AGENT_PUBLIC_MAX_FILE_MB` | Variable | `64` | Maximale Einzeldateigröße für Public-Upload/Publish (1–512) |
| `AGENT_MAX_GPU_DURATION` | Variable | `120` | Hartes Cap (Sekunden) für dynamische `@spaces.GPU`-Dauern |
| `AGENT_MIN_FREE_GB` | Variable | `5.0` | Freiplatz-Vorprüfung auf `/tmp` vor Jobs (inkl. Auto-Retention) |
| `AGENT_MAX_CACHED_MODELS` | Variable | `1` | LRU-Limit geladener Pipelines im CPU-RAM |
| `AGENT_LOG_MODE` | Variable | `normal` (`debug` in `dev`) | `off` · `normal` · `debug` (immer gescrubbt) |

### Öffentliche APIs (34 benannte Endpunkte – alle mit `@guarded`)
| Bereich | `api_name` | Zugriff / Kosten |
|---|---|---|
| Status & TM | `/health`, `/tm_snapshot`, `/list_processes` | rollengefiltert · CPU |
| Eigene Jobs | `/list_my_jobs`, `/attach_job`, `/stop_job` | nur eigene `actor_id` · CPU |
| Prozesse | `/kill_process` | Owner (System/Mount/Server geschützt) · CPU |
| Modelle | `/inspect_model` | öffentliche Repos lesbar · CPU |
| Modelle | `/preload_model`, `/unload_models` | Owner · CPU (0 GPU-s) |
| Bild & Video | `/generate_image` | Owner · **GPU** (Doppel-Lock) |
| Blender | `/install_blender` | Owner · CPU |
| Blender | `/blender_render` | Owner voll · Showcase-Gast mit AST-Sandbox & Caps · CPU / **GPU** |
| Runner | `/run_cpu` · `/run_gpu` | Owner · CPU / **GPU** |
| Dateien | `/list_files`, `/fetch_file`, `/list_tree` | Owner voll · Gast nur `public_showcase_files/` + eigenes Home · CPU |
| Publish & Retention | `/publish_file`, `/cleanup_storage`, `/cleanup_public` | Owner/Agent · CPU (beide Cleanups Default = Dry-Run; `/cleanup_storage` rührt Public nie an, `/cleanup_public` schützt `manifest.json`, `index.html`, `steps/`) |
| Verlauf & Showcase | `/list_jobs`, `/sync_jobs`, `/showcase_content` | rollengefiltert / öffentlich · CPU |
| Settings & Backup | `/save_settings`, `/reload_settings`, `/export_backup`, `/import_backup` | Owner-only für private Werte · CPU |
| Worker-Mailbox | `/propose_job`, `/get_proposal`, `/submit_signed_envelope` | Owner · CPU (kein Privkey!) |
| Worker-Mailbox | `/poll_signed_job`, `/report_job_result` | `AGENT_WORKER_TOKEN` (Bearer) · CPU |

---

## 🇬🇧 English

### Highlights
- **Fail-closed by design:** Single env bootstrap + purge of app secrets; allowlist-only child env; initial Gradio `/config` contains zero private values; every listener (even `api_name=False`) re-derives roles per call from `gr.OAuthProfile` (never `gr.State`).
- **Stable owner identity:** HF-OIDC `sub` pinned on first owner login (`bucket_rules/owner_identity.json`) or enforced via `AGENT_OWNER_SUB` – immune to username renames/recycling. Owner sign-in should use the direct `*.hf.space` URL (third-party cookies in iframes).
- **Local-first signing:** Optional local Ed25519 request signing (`AGENT_APPROVER_PUBKEY` on Space) and a keyless proposal mailbox for your local approval worker. Private keys never live on the Space.
- **Dynamic models (image & video):** No hardcoded whitelist. `/inspect_model` resolves any HF diffusers pipeline (`model_index.json` + safetensors sizes) – FLUX, SDXL, Qwen-Image, Wan video, single-file `.safetensors` and stacked LoRAs (custom/private assets owner-only). Reports `cold` / `warm` / `hot` runs with load/transfer/inference timings.
- **Honest Task Manager & Agent↔Browser bridge:** Compact 1-line header, single set of meters separating heap (`anon`) from reclaimable page cache (`file`), PSS per category (`System/App/Tools/AI`), auto-refresh 3 s (1–60 s), and live attach/stop for agent-started jobs from any verified owner browser session.
- **Dual-bucket public showcase (opt-outable):** `public_showcase_files/<key>` routes to the dedicated world-readable bucket mounted at `/public_files` (`<user>/public_showcase_files`: static `index.html` demo page, `manifest.json`, `steps/`, `gallery/`, `public_index.json`), falling back to `/data/public_showcase_files/` when no second bucket is mounted. Only owner-guarded app endpoints can write (`/publish_file`, max `AGENT_PUBLIC_MAX_FILE_MB`, secret filenames blocked, deterministic `gallery/<hash8>_<name>`) or clean (`/cleanup_public`, dry-run by default, core tutorial protected). Guests get a strictly capped Blender demo (AST scene-builder allowlist + alias resolution + restricted runtime builtins); guest GPU requires HF sign-in and uses **the guest's own ZeroGPU quota**.
- **Durable delta-sync & process-group safety:** Immediate per-file persistence to the bucket, delta-only workspace sync, SHA256-verified multithreaded Blender setup, post-`exec` render-setting enforcement, and whole-process-group timeout (`SIGTERM → SIGKILL`) returning partial logs and finished frames.

### Repository layout
- `app.py`, `i18n.py` – fail-closed Gradio UI, Verify-First load, 34 guarded named APIs, DE/EN bindings, live `AGENTS.md`
- `runtime_config.py`, `security_guard.py` – env bootstrap, `SecretBox` + scrubber, OIDC `sub` & Ed25519 auth, payload-free deny audit, universal listener guard
- `jobregistry.py`, `mailbox.py` – cross-session job attach/stop registry & keyless local-worker proposal mailbox
- `models.py` – dynamic hub model inspection, RAM-guarded CPU preload (`cold/warm/hot`), LoRAs/filters, heap-verified unload
- `workers.py` – process-group runner, live-log generators, guest AST sandbox & caps, SHA256/multithread Blender installer, post-`exec` enforcement, image/video inference
- `taskmgr.py`, `limits.py` – cgroup CPU/heap/cache metrics, categorized PSS process table, protected FUSE/server PIDs, allowlist child env
- `storage.py` – dual-bucket router (`/data` private + `/public_files` public + `list_bucket_tree` API fallback), scope-safe bucket detection, TOFU `sub` pin, delta sync, private & public indexes, `/cleanup_storage` + `/cleanup_public`, guarded publish
- `agent_client.py`, `mcp_server.py`, `requirements-client.txt`, `integrations/` – local SDK/CLI (with local Ed25519 signing) & 30-tool MCP stdio server
- `tests/test_offline.py` – offline/CPU security & E2E Blender tests (0 GPU)
- `docs/` – `SECURITY.md`, `LIMITS.md`, `RULES.md`, `MCP.md`, `WEB_AGENT_PROMPT.md`
