# Agenten-Regelwerk / Agent Ruleset (DE / EN)
<!-- Updated: 2026-12-07 13:13 UTC -->

Verbindlich für **alle** KI-Agenten (Coding-Agents, Web-Agents, MCP-Clients, Shell-Automatisierungen), die diesen Space nutzen oder weiterentwickeln.

---

## 🇩🇪 Regeln (verbindlich)

> **CURRENT vs PLANNED:** `docs/ROADMAP.md` trennt den heutigen Gast-Showcase und die echten Sicherheitsregeln vom geplanten rein erklärenden `showcase.py`. Die Umstellung ist noch nicht implementiert. `5` vs. `2048` Samples bleibt ungeklärt; keine Schuldzuweisung/Gradio-Limit-Behauptung ohne reproduzierten Browser-Request. Vor Umbau der Auth-/GPU-/Bucket-Pfade separat fragen und PR-only arbeiten.

### 1. Menschliches Go-Gate & Safe-Mode (oberste Priorität)
1. **Kein Code ohne Go:** Wenn der Nutzer das Schreiben von Code an ein explizites „Go“ bindet oder zurücknimmt, werden **keine** Repo-Dateien editiert – nur geplant/dokumentiert.
2. **Nur Pull Requests:** Niemals direkt auf `main` pushen (`HfApi.create_commit(..., create_pr=True)`). Vor größeren Eingriffen einen Backup-Branch anlegen (z. B. `backup/<datum>`).
3. **Kein Restart durch Agenten:** `restart_space()` / Factory-Reboot / Hardware-Wechsel / Secret-Änderungen per API nicht ausführen – der Nutzer reviewed jede Zeile, merged und startet selbst.
4. **Lesetempo respektieren:** Keine überraschenden Massen-Edits mitten im Review; bei Architekturänderungen zuerst kurz abstimmen (Stichpunkte statt Romane).

### 2. GPU-Kostenschutz (ZeroGPU)
1. **Default ist IMMER CPU:** `/run_cpu`, `/preload_model`, `/inspect_model`, `/install_blender`, `/blender_render(device="CPU")` kosten **0 GPU-Sekunden**.
2. **Einzel-Freigabe zwingend:** Vor `/generate_image` (Bild **oder** Video), `/run_gpu` und `/blender_render(device!="CPU")` auf ZeroGPU **immer** den Nutzer um explizite Freigabe für genau diesen Aufruf fragen (inkl. geschätzter `duration`!).
3. **Doppel-Lock:** Nur mit `session_unlock=True` **UND** `confirm_gpu=True` aufrufen; `AGENT_CLIENT_ALLOW_GPU=0` lokal beachten; `AGENT_ALLOW_GPU=0` serverseitig respektieren.
4. **Minimal dimensionieren:** Kleinste sinnvolle Auflösung/Steps/Frames wählen (z. B. SDXL-Turbo 512×512, 2 Steps; Wan-Test 480p/256 px & wenige Frames); Tagesbudget des Nutzers nie überschreiten.
5. **Cold ≠ GPU:** Ein `cold`-Preload lädt auf CPU (0 GPU-s). Erst `/generate_image` reserviert GPU-Sekunden. Nach Tests `/unload_models` aufrufen und Heap-Differenz prüfen.

### 3. Sicherheit, Identität & Schlüssel
1. **Private Keys bleiben lokal:** Niemals Ed25519-Privkeys, `AGENT_OWNER_KEY`, Tokens oder Cookies in den Space, ins Repo, in Backups, in URLs oder in Logs schreiben/ausgeben.
   - Im Space liegt höchstens `AGENT_APPROVER_PUBKEY` (öffentlich).
   - Lokale Dateiänderungen beim Nutzer laufen nur als Proposal → lokaler Diff → lokale Signatur → lokaler Worker (siehe `docs/SECURITY.md`).
2. **HF-OAuth richtig prüfen:** `request.username` ist bei HF-OAuth leer! Rollen immer aus `gr.OAuthProfile` (`profile["sub"]` + Pin in `bucket_rules/owner_identity.json` bzw. `AGENT_OWNER_SUB`) oder gültiger Ed25519-Signatur ableiten – **pro Aufruf frisch**, nie aus `gr.State`.
3. **Jeder Listener ist API:** Jeder neue Gradio-Event-Handler (auch `api_name=False`, `select`, `change`, `tick`) **muss** `@guarded(...)` aus `security_guard.py` verwenden. Generator-Handler brauchen den Generator-Wrapper des Guards.
4. **Fail-closed:** Fehler in Auth/Load → Gastansicht. Verweigerte Zugriffe nur ohne Payloads auditieren (`audit_denied(handler, actor, reason)`).
5. **Env nur im Bootstrap:** Keine neuen `os.getenv`/`os.environ`-Zugriffe für Secrets außerhalb `runtime_config.bootstrap_from_env()`. Kindprozesse nur über `limits.build_child_env()` starten; Ausgaben immer durch `runtime_config.scrub()`.
6. **Gast-Demo nicht aufweichen:** AST-Szenebau-Allowlist (inkl. Alias-Auflösung & `bpy.ops`-Gruppen-Allowlist), Restricted Builtins im Gast-`exec` und Gast-Caps (`apply_guest_blender_caps`, Nach-`exec`-Pixel-Deckel) nicht umgehen. Gast-GPU nur für `actor.is_hf_logged_in` (eigene Quota des Gasts).
7. **Public-Bucket = weltlesbar:** `public_showcase_files/<key>` liegt im dedizierten Public-Bucket (`/public_files`) bzw. Fallback-Präfix. Schreiben/Löschen nur über Owner-geguardete App-Endpunkte. Niemals Secret-Dateien, private Client-Pfade oder unzensierte/NSFW-Outputs nach `public_showcase_files/` veröffentlichen (HF-Sperr-Risiko). Private Checkpoints, LoRAs, Filter und `modules/` niemals Gästen ausliefern.
8. **Public säubern kontrolliert:** `/cleanup_storage` fasst Public nie an; für Public-Aufräumarbeiten erst `/cleanup_public(..., confirm=False)` (Dry-Run) prüfen und erst bei passender Trefferliste `confirm=True`. `manifest.json`, `index.html` und `steps/` sind Kernbestand und bleiben geschützt.

### 4. Hardware, Pfade & Speicher
1. **Container statt Host:** Threads via `effective_cpus()`, RAM via `available_container_ram_bytes()`, Disk via `ensure_free_space()`. Niemals `os.cpu_count()` oder `psutil.virtual_memory().total` als Job-Budget nutzen.
2. **Keine Roh-Pfade:** Alle Bucket-/Mount-Pfade durch `safe_relpath()` + `check_actor_path()` + `_mount_file()` führen. ZIPs nur über `_safe_extract_zip()` entpacken. Unbekannte Top-Level-Pfade gehören nach `misc/`.
3. **Dauerhafte Kopie sichern:** Wichtige Job-Artefakte (Skript, `meta.json`, Log, Einzel-Outputs) sofort in den Bucket schreiben, nicht nur als ZIP in `/tmp`. Blender-Jobs mit 0 Frames nicht als Erfolg melden, auch wenn Exit 0/ZIP vorhanden ist; bei langen CPU-Renders zuerst 8–32 Samples/1 Frame empfehlen.
4. **Keine Riesen-Scans:** Für private Listen `bucket_rules/index.json` und für öffentliche Listen `public_index.json` (bzw. `list_bucket_tree` im API-Modus) nutzen statt unbegrenztem `rglob` auf den FUSE-Mounts `/data` und `/public_files`; Retention standardmäßig als Dry-Run (`confirm=False`).
5. **Nichts Systemkritisches killen:** PID 1, Gradio-Server-Kette und `hf-mount`/FUSE-Daemons sind tabu. Jobs über Prozessgruppen (`/stop_job` / `/kill_process`) mit `confirm` beenden. Der UI-Not-Aus läuft ohne Queue, nutzt den frisch geprüften Actor und danach die Registry-Eigentümerprüfung; nie ungeprüfte Job-ID/PID direkt killen.
6. **Modellgewichte nicht pauschal nach `/data`:** Hub-Cache bleibt in `/tmp/hf_home`; nur bewusst vom Owner abgelegte `.safetensors`/LoRAs/Filter liegen in `modules/`.

### 5. Offene Standards & Codequalität
1. **Kein OpenAI-Support:** Keine OpenAI-SDKs, Adapter oder Beispiele hinzufügen. Schnittstellen offen halten (`gradio_client` + MCP 1.x/2.x).
2. **Neutral & portabel:** Keine persönlichen Usernamen/Space-IDs im Code oder in Docs – Auto-Ableitung (`HF_SPACE_ID`, `whoami()`) + `<INPUT_*>`-Platzhalter.
3. **Keine Status-Emojis:** Statt `✅/❌/⚠️` immer `[OK]`, `[FEHLER]`, `[GESPERRT]`, `[HINWEIS]` + CSS-Badges. Vollständige DE/EN-Parität in `i18n.py`.
4. **API-Stabilität:** Bestehende `api_name`s und führende Parameter nicht brechen; neue optionale Parameter nur hinten mit sicheren Defaults anhängen; finale Generator-Rückgabetupel abwärtskompatibel halten (Client parst sowohl neue als auch alte Aritäten).
5. **Begründung im Code:** Sicherheitsrelevante „Warum“-Entscheidungen direkt als kurzen Kommentar an die Stelle schreiben (z. B. warum `bpy.ops.render.render` im Gast-AST gesperrt ist).
6. **Doku & Tests in jedem PR:** `CHANGELOG.md` (mit UTC-Zeitstempel), `README.md`, `AGENTS.md`, `docs/SECURITY.md`, `docs/LIMITS.md`, `docs/RULES.md`, `docs/MCP.md`, `docs/WEB_AGENT_PROMPT.md`, `agent_client.py`, `mcp_server.py` und `tests/test_offline.py` im selben PR aktualisieren.

---

## 🇬🇧 Rules (binding)

1. **Human Go-gate & PR-only:** Never edit repo code without explicit Go when gated; never push directly to `main`; never restart the Space or change billing/secrets via API. Use `create_pr=True` and backup branches.
2. **CPU first, explicit GPU approval:** Default to `/run_cpu`, `/inspect_model`, `/preload_model`, `/install_blender`, and CPU Cycles (0 GPU seconds). Before any GPU call (image, video, `run_gpu`, non-CPU Blender), ask the user for explicit approval of that exact call and its estimated `duration`. Enforce `session_unlock=True AND confirm_gpu=True` plus `AGENT_CLIENT_ALLOW_GPU`. Cold preloads use CPU only.
3. **Keys stay local:** Never place Ed25519 private keys, owner keys, tokens, or cookies in the Space repo, backups, URLs, or logs. Local machine changes go through the keyless proposal mailbox → local diff review → local signature → hardened local worker.
4. **Auth on every listener:** `request.username` is empty for HF OAuth. Derive roles freshly per call from `gr.OAuthProfile["sub"]` (pinned or `AGENT_OWNER_SUB`) or verified Ed25519 signatures – never from `gr.State`. Wrap every Gradio listener (including `api_name=False`) with `@guarded`. Fail closed on any error; audit denials without payloads.
5. **Secrets, dual buckets & subprocesses:** Read env only in `runtime_config.bootstrap_from_env()`, scrub all outputs via `scrub()`, spawn child processes only with `build_child_env()`. Never weaken the guest AST scene-builder allowlist, alias resolution, restricted builtins, or post-`exec` pixel/sample caps. Guest GPU requires HF sign-in (guest's own quota). `public_showcase_files/` (`/public_files`) is world-readable: only owner-guarded app calls may write it; never publish secrets, private paths, or custom/NSFW outputs there. Use `/cleanup_public` dry-run first (`confirm=False`) before deleting matched public files; core `manifest.json`, `index.html`, `steps/` stay protected.
6. **Container budgets & safe storage:** Size jobs by cgroup CPU/RAM/disk, never host totals. Validate all paths (`safe_relpath`, `check_actor_path`, `_target`/`_mount_file`), extract ZIPs only with `_safe_extract_zip`, persist per-file copies immediately, prefer `bucket_rules/index.json` / `public_index.json` over FUSE `rglob`, keep cleanup dry-run by default, and never kill PID 1, server, or `hf-mount` (either mount).
7. **Open standards & quality:** No OpenAI adapters/SDKs. No personal IDs in code/docs (`<INPUT_*>`). No status emojis (`[OK]`/`[ERROR]`). Keep DE/EN parity, backward-compatible API tails, inline "why" security comments, and update changelog + all docs + tests in the same PR.
