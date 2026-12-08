## 2026-12-08 16:00 UTC — Owner monitor bridge (PR candidate)

- DE: Read-only Owner-Übersicht unter dem vorhandenen Gradio-Entrypoint; zusätzlicher Kern-Guard/Audit; keine Job-/GPU-Aufrufe oder Prozesssteuerung. Alt-App bleibt aktiv.
- EN: Add a read-only owner monitor to the existing Gradio entry point with a second core policy/audit check. No job/GPU execution or process control; legacy app remains active.
- Scope: initial bridge only, not full migration of customers, persistent GO, REST/MCP or the old handlers.

# Changelog

Alle nennenswerten Änderungen an diesem Projekt werden hier dokumentiert (Format nach [Keep a Changelog](https://keepachangelog.com/de/1.1.0/)).
Lizenz / License: **AGPL-3.0** · Zeitstempel in **UTC**.

## [Unreleased] – PR #9: Dokumentation der nächsten Architekturphase (docs only)
> 2026-12-07 13:13 UTC · **Nur Dokumentation:** keine Code-/Secret-/Mount-/Server-/GPU-Änderung.

### Documentation
- `docs/ROADMAP.md` hält CURRENT, OBSERVED, OPEN und PLANNED strikt auseinander: bestehende Gradio-/Python-Architektur, 5-vs.-2048-Sample-Diskrepanz (Browser-Ursache nicht nachgewiesen), Stop-Button unter Last noch ungetestet, Gradio-Queue-Indikator statt behauptetem Audit-Fehler, einmaliger Gast-Dateibaum-403, sicherer Pfad zu immutablem `JobSpec` + schlankem Gradio-Adapter + später Docker/CLI.
- Geplantes **nicht interaktives**, schaltbares Public-Showcase in einer einzigen root-level `showcase.py` mit geprüften Bildern, tatsächlich öffentlich zugänglichen Repo-Links und Clone-Anleitung. Der heutige interaktive Gast-Showcase bleibt **bis zu einem separaten Code-PR** unverändert; keine automatische Bucket-Löschung oder Secret-/Sichtbarkeitsänderung.
- PyFundaments dient als **Strukturvorbild** (Config-/Policy-/Security-/Debug-Trennung), nicht als Drop-in. Keine Übernahme von vollständigem Env-Dump/`get_all`, eigenem Password-/SQLite-/PostgreSQL-Authstack oder unsicheren Credential-Logs. Referenz/Abgrenzung in der Roadmap.
- README, AGENTS, Security, Limits, Rules, MCP und Web-Agent-Prompt verlinken und markieren die Roadmap als Planung. Keine API-Zahlenänderung; keine Repo-Personennamen/-IDs.

## [PR #8] – Stop-Job-Button sofort & ohne doppelte Auth
> 2026-12-07 12:57 UTC · Safe-Mode: PR-only, 0 GPU, kein echter Prozess für den Test gestoppt.

### Fixed
- **Stop Job oben:** Der geschützte UI-Handler ruft die Job-Registry direkt mit dem bereits frisch verifizierten Actor auf statt nochmals den API-Guard zu durchlaufen. `Confirm stop` bleibt Pflicht, leere Job-ID liefert eine sichtbare Meldung, Fremd-/Systemprozesse bleiben durch Registry und PID-/PGID-Schutz blockiert. Der Stop-Button nutzt `queue=False`, damit er nicht hinter langen Render-/Runner-Events warten muss. `/stop_job`-API bleibt unverändert.
- **Task-Runner-Log:** Das kurze orange Blinken bei schnellen Jobs ist Gradio-Queue-/Live-Update-Anzeige; kein Hinweis auf einen Audit-Fehler. Keine Änderung ohne reproduzierbaren Fehler.
- **Regression:** UI-Stop mit gemockter Registry prüft Owner-/Visitor-Actor, fehlendes Confirm/Job-ID und `queue=False` – kein echter Prozess wird gestoppt.

## [PR #7] – Blender-UI meldet fehlende Frames ehrlich
> 2026-12-07 12:46 UTC · Safe-Mode: PR-only, kein Restart/kein GPU-Test.

### Fixed
- **Blender-UI:** Ein Owner-Render mit 2048 Samples wurde vor dem ersten gespeicherten Frame beendet; `meta.json` meldete `returncode=0`, `renders=0` und ein 1-KB-ZIP (nur Skript). Die Galerie konnte korrekterweise nichts zeigen, aber die UI meldete irreführend Exit 0 ohne Fehler. Nun gelten 0 Frames als `meta.status=error`/Job-Fehler, der Render-Log beginnt mit `[FEHLER] Kein Frame`, und die Statuszeile bleibt auch bei langen Logs erhalten. ZIP/Teildaten bleiben als Diagnose verfügbar. Ein zweisprachiger Hinweis im Blender-Lab erklärt, wann Frames erscheinen und empfiehlt 8–32 Samples/1 Frame für schnelle CPU-Vorschau. Die gespeicherten Owner-Samples werden nicht geändert.
- **Regression:** Simulierter Exit 0 mit 0 Frames und langem Log muss als Fehler im UI-Output und Joblog erscheinen.

## [PR #6] – Gradio-6.33-Guard-Hotfix
> Status: PR-only; Live-Verifikation nach manuellem Merge/Restart durch den Owner. Keine lokalen Tests nach Nutzeranweisung.

### Fixed
- **UI-Listener mit positional `_actor`:** Gradio 6.33 übergibt `profile`, `request` und das Default-`_actor` teils positional. Der Guard ergänzte `_actor` fälschlich zusätzlich als Keyword → `TypeError: on_load() got multiple values for argument '_actor'` und Fehler in allen UI-Elementen. Der Guard bindet jetzt die Originalsignatur einmal und ersetzt `_actor` in `BoundArguments`, unabhängig von positional/Keyword. Auch Generator-Listener benutzen dieselbe Bindung. Ungültige Signaturen werden payload-frei auditiert und fail-closed abgelehnt; ein übergebener Actor wird nie als Rolle vertraut.
- **Regressionstest:** Positional-Aufrufe von `on_load`, Showcase-Stepper und Generator-Handler, plus Owner-Spoofing ohne OAuth-Profil und gemischte Duplicate-Argumente.

## [PR #5] – Security, Dynamic Models, Showcase & Local-Worker Mailbox
> Letzter Abgleich / Last updated: **2026-12-07 11:40 UTC** (12:40 CET)

### Added
- **Zentrales Runtime-Bootstrap (`runtime_config.py`):** Einmaliges Lesen von `os.environ` in `app.py` → immutable `ServerConfig` + RAM-only `SecretBox`; App-Secrets werden danach aus `os.environ` entfernt (Gradio/HF-Interna wie `SPACE_SIGNING_SECRET` bleiben nur für Gradio selbst lesbar, stehen aber im Log-Scrubber).
- **Zentraler Log-Scrubber:** Maskiert alle bekannten Secret-Literale, `hf_…`-Tokens, `Bearer …` und Auth-Header in UI, Dateien, Logs und verschachtelten Exception-Ketten.
- **HF-OAuth & stabile Owner-Identität:** `gr.LoginButton()` + `gr.OAuthProfile` (`sub` aus HF-OIDC statt leerem `request.username`). TOFU-Pinning der `sub` unter `bucket_rules/owner_identity.json` (atomar via `O_EXCL`) oder harte Vorgabe via `AGENT_OWNER_SUB` – schützt vor Username-Umbenennung/-Recycling.
- **Lokale Ed25519-Agent-Authentifizierung:** `agent_client.py` signiert Requests lokal (`X-Agent-Signature`, `X-Agent-Nonce`, `X-Agent-Timestamp`, `X-Agent-Body-Sha256`, Domain `agent-workstation/space-api/v1`). Der Space hält nur `AGENT_APPROVER_PUBKEY` und prüft Signatur + Skew (≤ 120 s) + Nonce-Replay-Cache. `AGENT_OWNER_KEY` bleibt als rotierbarer Fallback optional.
- **Zentraler Handler-Guard (`security_guard.py`):** Jeder Gradio-Event-Listener (inkl. `api_name=False`, `select`, `change`, `tick`, `load`) prüft die Rolle pro Aufruf frisch (Generator-sicher via `yield from`). Verweigerte Zugriffe werden payload-frei auditiert (`{ts, handler, role, actor_hash, reason}`).
- **Fail-closed UI-Build & Verify-First-Load:** Initiale Gradio-`/config` enthält ausschließlich öffentliche Defaults; private Tabs, Favoriten, Pfade und Admin-Controls werden erst nach serverseitiger Profil-Verifikation im `demo.load()`-Roundtrip eingeblendet. Jeder Fehler fällt auf die Gastansicht zurück.
- **Serverseitige Live-Job-Registry (`jobregistry.py`):** Verbindet Agent- und Browser-Sessions über `actor_id="owner"`. Laufende Jobs lassen sich aus jeder verifizierten Owner-Session live attachieren (`/attach_job`) oder als ganze Prozessgruppe stoppen (`/stop_job`, SIGTERM → 5 s → SIGKILL). Prozessübergreifende `.pgid`-Brücke für ZeroGPU-Fork-Worker.
- **Dynamische Modell-Registry ohne Whitelist (`models.py`):** `/inspect_model` liest `model_index.json` (`_class_name`) und `.safetensors`-Dateigrößen via `HfApi.model_info(files_metadata=True)`. Unterstützt beliebige `DiffusionPipeline`-Klassen (FLUX, SDXL, SD1.5, Qwen-Image, Wan/Video, Single-File `.safetensors`) ohne Codeänderung.
- **Video-Pipelines (Wan & Co.):** MP4-Export via `imageio-ffmpeg` + Poster-PNG; `/generate_image` erkennt Modalität automatisch. Neue Dependencies: `imageio`, `imageio-ffmpeg`, `ftfy`, `cryptography`.
- **Cold / Warm / Hot Run-Telemetrie:** Unterscheidung `cold` (Download+CPU-Load), `warm` (CPU-Cache-Hit), `hot` (VRAM-resident auf Dedicated GPU) inkl. `download_load_s`, `vram_transfer_s`, `inference_s` in UI, SDK & MCP.
- **Eigene Checkpoints, LoRAs & Filter (Owner-only):** Single-File `.safetensors` aus HF (`repo::file.safetensors` / URL) oder `modules/checkpoints/`; LoRA-Stacking mit `scale`; Prompt-Filter vor der GPU-Inferenz und Bild-Filter nach dem Rendern (vor Speicherung/Anzeige) aus `modules/filters/`.
- **Showcase-Modus (`SHOWCASE_MODE=auto|true|false`):** Variabler Showcase- & Tutorial-Tab ganz rechts mit Stepper (Zurück/Weiter), „Beispiel-Szene ins Blender-Lab laden“ und Galerie. Editierbare Inhalte unter `public_showcase_files/` (werden beim Start nur angelegt, nie überschrieben).
- **Doppel-Bucket-Routing (privat `/data` + öffentlich `/public_files`):** Virtuelle Pfade `public_showcase_files/<key>` werden über `storage._Target` direkt im dedizierten Public-Bucket (`AGENT_PUBLIC_MOUNT_PATH=/public_files`, `<user>/public_showcase_files` aus Token-Scopes oder `AGENT_PUBLIC_BUCKET_ID`) gespeichert; ohne zweiten Bucket greift `/data/public_showcase_files/<key>`. API-Fallback nutzt `list_bucket_tree` + `batch_bucket_files` getrennt pro Bucket; die App legt nie ungefragt öffentliche Buckets an und ändert nie deren Sichtbarkeit.
- **Öffentliche Demo-Seite & Public-Index:** Beim ersten Start werden `manifest.json`, `steps/*` und eine eigenständige statische `index.html` (liest nur `manifest.json`, verlinkt Space & Beispiel-Szene, keine externen Skripte) sowie `public_index.json` im Public-Bucket angelegt – bestehende Dateien werden nie überschrieben.
- **Gehärtetes Publish & Public-Cleanup (`/cleanup_public`, 34. API):** Publish legt private Quellen deterministisch als `public_showcase_files/gallery/<sha8>_<name>` ab (keine Owner-Ordnerstruktur im weltlesbaren Bucket, kollisionsfrei zwischen Jobs, exaktes Unpublish). Secret-Dateinamen (`.env*`, `id_*`, `*.pem`/`*.key`, `owner_identity.json`, `credentials*`) und Dateien über `AGENT_PUBLIC_MAX_FILE_MB` (Default 64 MB) werden blockiert. `/cleanup_public(prefix="gallery/", older_than_hours=0.0, confirm=False)` gibt Owner **und** Agent (Owner-Key/Ed25519) kontrollierte Löschrechte: Default Dry-Run, nur `gallery/`, `pages/`, `uploads/`, `tmp/`, `agent/`, `btmp/`, max. 200 Dateien/Lauf; `manifest.json`, `index.html`, `steps/` und Bucket-Wurzel bleiben immer geschützt.
- **Sichere Gast-Blender-Demo:** Dreistufig: (1) Python-AST-Allowlist für Imports (`bpy`, `bmesh`, `math`, `mathutils`, `random`), Alias-Auflösung (`from bpy import ops`, `r = b.ops.render`), **`bpy.ops.*`-Szenebau-Allowlist** statt Sperrliste (`wm.*`, `render.*`, `export*`/`import*`, `script.*`, `preferences.*`, `font.open` blockiert) sowie Sperre für `load`/`save*`/`write`/`libraries`/`bpy.app`/`bpy.types`/`bpy.utils`/`bpy.path`/`mro`; (2) **Restricted Builtins** im Gast-`exec` (kein `open`/`eval`/`exec`/`getattr`/`type`, `__import__` nur für erlaubte Module); (3) harte Caps inkl. Nach-`exec`-Pixel-Deckel:
  - Anonym: CPU ≤ 8 Samples @ 256 px, 1 Frame, ≤ 30 s, 10 s Cooldown, 1 paralleler Slot, 0 GPU.
  - HF-eingeloggt: ≤ 32 Samples @ 512 px, CPU ≤ 90 s, GPU (OPTIX/CUDA) ≤ 20 s auf **eigener ZeroGPU-Quota des Gasts** + explizitem `confirm_gpu`.
- **Lokale Worker-Mailbox (`mailbox.py`):** `/propose_job`, `/get_proposal`, `/submit_signed_envelope` (Owner) sowie `/poll_signed_job`, `/report_job_result` (`AGENT_WORKER_TOKEN`). 1 MB Envelope-Limit, Worker-/Hash-Bindung, max. 20 s Long-Poll – **kein Private Key auf dem Space**.
- **Prozessgruppen-Runner (`workers.py`):** `Popen(start_new_session=True)` mit Logdateien statt RAM-Puffer; Gruppen-Timeout wartet auf alle lebenden Gruppenmitglieder (inkl. Enkelprozesse), liefert Teil-Logs + fertige Frames (`timed_out=True`, Exit `124`).
- **Blender-Lifecycle:** Nach User-`exec` erneutes Erzwingen von Engine/Device/Samples/Threads/PNG/`renders/frame_`; Einsammeln selbst gerenderter User-Bilder statt Doppel-Render; Live-Log-Generator (~0,8 s) mit `Sample x/y`-/Tiles-/ETA-Fortschritt.
- **SHA256-geprüfter Multithread-Blender-Installer:** Offizielle `blender-<version>.sha256` von `download.blender.org`, Install-Lock, Download-Timeout, `xz -T<cpus>`, Staging + atomarer Swap nach `/tmp/blender`.
- **Linux-artiges Bucket-Layout:** `public_showcase_files/` (einzige öffentliche Wurzel), `home/owner/`, `home/users/<sub_hash>/`, `agent/`, `btmp/`, `logs/`, `modules/`, `bucket_rules/`, `dumps/`, `backups/<YYYYMMDD_HHMMSS>/`, `docs/`, `tools/`, `misc/`. Legacy-Fallback für `state/` und `public/`.
- **Dateien- & Output-UX:** Bucket-Baum `/list_tree`, klickbare Dateitabelle mit Inline-Bildvorschau, `gr.Model3D` (`.glb`/`.obj`), Owner-Publish/Unpublish nach `public_showcase_files/`, 384-px-Thumbnails.
- **Delta-Sync, Index & Retention:** Nur geänderte Dateien synchronisieren, `outputs_delta.zip` statt Voll-Workspace-Zip, `bucket_rules/index.json` statt Voll-`rglob`, `/cleanup_storage` (Default Dry-Run, schützt aktive Jobs und Stammdaten).
- **Workarounds & Opt-in-Metriken:** Jeder Job führt einen DE/EN-Workaround-Trace; Peak-PSS/RSS und CPU-Zeit nur auf explizites Opt-in (`collect_metrics=True`).
- **Dokumentation:** Neu `docs/SECURITY.md` (Trust-Grenzen & gehärtetes lokales Worker-Protokoll); aktualisiert `README.md`, `AGENTS.md`, `docs/LIMITS.md`, `docs/RULES.md`, `docs/MCP.md`, `docs/WEB_AGENT_PROMPT.md`, `integrations/`.

### Changed
- **UI-Header:** Schmale 1-Zeilen-Kopfzeile mit `gr.LoginButton()` und kompaktem `DE | EN`-Switch; GPU-Unlock & einzige CPU/RAM-Anzeige im Task-Manager (keine doppelten Balken mehr).
- **RAM-Metriken:** Trennung von **Heap (`anon`)** und freigebarem **Page-Cache (`file`)**; Prozentanzeige `<1%` / eine Dezimalstelle statt irreführendem `0%`; Vormessung beim Modul-Import.
- **Task-Manager:** Auto-Refresh ab Start an (3 s Default, Slider 1–60 s), Standardansicht **alle Prozesse**, Kategorien `System · App · Tools/Tasks · AI/Modelle`, PSS statt RSS gegen Doppelzählung, `hf-mount`/FUSE-Daemons kill-geschützt.
- **Unload:** Löst LoRAs, Accelerate-Hooks, Submodul-Referenzen & ZeroGPU-Referenzen, führt `gc.collect()` + `malloc_trim(0)` aus, blockiert nicht auf laufende Preloads und meldet Heap vorher/nachher + sofortige UI-Aktualisierung.
- **Client & MCP:** `mcp_server.py` auf **30 Tools** (inkl. `studio_cleanup_public`) und `agent_client.py` auf **34 Endpunkte** (inkl. `cleanup_public` + CLI `cleanup-public`) erweitert; `requirements-client.txt` ergänzt `cryptography>=42.0.0` für lokale Ed25519-Signatur. Bild-/Render-Tools liefern standardmäßig 384-px-JPEG-Thumbnail/Poster als `ImageContent` + JSON mit `hf://buckets/...`-URI & `fetch_hint`. Übergangs-Kompatibilität zu älteren Space-Revisions.

### Fixed
- **Bucket-Auto-Auswahl bei mehreren Scopes:** `whoami()` listet Scopes alphabetisch (`<user>/public_showcase_files` vor `<user>/<space>`) – `scoped_buckets[0]` hätte im API-Modus den öffentlichen Bucket als privaten gewählt. Private Auswahl ignoriert jetzt Blattname `public_showcase_files` und bevorzugt `HF_SPACE_ID`; Public-Bucket wird separat aufgelöst.
- **Hub-2.6-API-Fallback:** Nicht existierendes `HfApi.list_bucket_files` durch `HfApi.list_bucket_tree` (Mount + API für privat & öffentlich) ersetzt; `hf://buckets/<user>/public_showcase_files/<key>` und `/public_files/<key>` normalisiert `safe_relpath` korrekt auf den virtuellen Public-Root.
- **Showcase-Gast-E2E (echter FUSE-Test):** Gast-Blender schlug mit `AccessDeniedError` fehl, weil `blender_render_job_stream` `user_scene.py`/Frames in den privaten Actor-Pfad hochladen wollte, und `store.log_job` schrieb am Actor-Gate vorbei `logs/jobs_<actor>.json` in den privaten Bucket. Neu `can_persist_private()`: Ohne `AGENT_GUEST_CAN_EXECUTE=1` liefern Gast-Renders Frames/ZIP/`Model3D` rein flüchtig an den Browser (`meta.ephemeral`, Trace `guest_ephemeral_only`, 0 Bucket-Writes); Gast-Joblog nur lokaler Ring ≤20 ohne `error`/`metrics`.
- **Generator-Deny-Tupel:** `on_deny` von `/blender_render`, `/run_cpu`, `/run_gpu` lieferte `iter([...])` zurück, das der Generator-Guard erneut als einzelnes `list_iterator`-Objekt in die Outputs `yield`te – liefert jetzt direkt das 4-/5-Tupel (Test prüft String-Log im Deny-Fall).
- **Gradio-6.33-Layoutwarnung:** Health/Debug-`Accordion` (`raw_acc`, default unsichtbar) aus `gr.Tabs()` auf `Blocks`-Ebene verschoben (`gr.Tabs` akzeptiert nur `gr.Tab`-Kinder; `load_outputs`-Reihenfolge unverändert).
- **Gast-AST-Umgehungen:** Alias-Zugriffe auf gesperrte Operatoren sowie Dateilese-/Schreibpfade über `bpy.data.images.load`, `image.save_render`, `bpy.data.libraries.write`, `bpy.data.texts.load`, `bpy.ops.wm.obj_export`, `bpy.app.timers` und `with open(...)` blockiert (zusätzlich Laufzeit-Builtins ohne `open`/freies `__import__`).
- 23-Punkte-Code-Review: Pfad-Traversal & Symlink-Escapes über `_mount_file`/`fetch_file`/`list_files`/`sync_prefix`, Zip-Slip inkl. ZIP-Symlinks, fehlendes `demo.queue()` auf Modulebene, optionaler `spaces`-Import außerhalb HF, `AGENT_GPU_SIZE` an `@spaces.GPU`, GPU-Timeout-Cap an `AGENT_MAX_GPU_DURATION`, erzwungene Thread-Limits, echter `/proc/self/mountinfo`-Check, atomares `save_config` unter Lock, präzise Secret-Regex (`SPACE_AUTHOR_NAME` bleibt lesbar).
- Live-Bug „Modell-Unload zeigt weiter ~8,7 GB RAM / kein Header-Refresh“ (Page-Cache vs. Heap vermischt + fehlendes `malloc_trim` + blockierender Preload-Lock + fehlendes `try/except`/UI-Update).

### Security
- Shell, Modell-Laden, Settings, Cleanup, Kill & Publish sind strikt Owner-only (unabhängig vom Showcase-Schalter), sofern nicht explizit `AGENT_GUEST_CAN_EXECUTE=1` gesetzt wird.
- Kein Private Signaturschlüssel verlässt jemals die lokale Maschine des Owners.
