# Hardware-Limits, RAM-Modell & Plattform-Regeln / Limits & Platform Rules
<!-- Updated: 2026-12-07 13:13 UTC -->

Alle Budgets werden **zur Laufzeit aus dem Container (`cgroup`)** gelesen – niemals aus den Gesamt-Host-Werten.
Damit läuft derselbe Code unverändert auf **ZeroGPU**, **Dedicated GPU** und **CPU-only** Spaces (auch kleineren Instanzen).

> **Open / offen:** Der vom Nutzer als 5 Samples gestartete Blender-Test loggte 2048 Samples; ein direkt mit 5 aufgerufener Handler gab 5 an den gemockten Worker weiter. Die Browser→Event-Grenze ist noch ungeklärt, nicht als Gradio-Limit bewiesen. Erst den angenommenen Wert vor Prozessstart als `JobSpec` erfassen; kein weiterer 2048-Sample-/GPU-Test ohne ausdrückliches Go. Geplante Docker-Portabilität und schlanker Gradio-Adapter siehe `docs/ROADMAP.md` (nicht implementiert).

## 1. Referenzmessung: ZeroGPU Space (`zero-a10g`)
| Ressource | Gesamt-Host (nicht budgetieren!) | Nutzbar im Container (`cgroup`) | Quelle im Code |
|---|---|---|---|
| CPU-Threads | 192 Threads (Intel Xeon Platinum 8559C) | **16 vCPUs** (`1600000 100000`) | `limits.cgroup_cpu_quota()` + `sched_getaffinity` → `effective_cpus()` |
| RAM | > 1 TiB Host | **96,9 GiB** (`104000000000` Bytes ≈ 104 GB) | `limits.cgroup_memory_limit()` (`/sys/fs/cgroup/memory.max`) |
| Lokale Disk (`/tmp`, Overlay) | gemeinsam | **150 GB** Space-Disk-Quota (`HF_SPACE_DISK_GB`) | `storage.disk_free_info()` = `min(/tmp frei, Quota − eigener Verbrauch)` |
| GPU | physisch nur im Burst gemountet | **RTX PRO 6000 Blackwell** · Slice `large` (48 GB, 1×) oder `xlarge` (96 GB, 2×) via `AGENT_GPU_SIZE` | `limits.gpu_devices()` (`nvidia-smi` nur innerhalb GPU-Kontext) |
| Persistenz (privat) | — | Privater **HF Bucket** unter `/data` (`fuse hf-mount`, idmapped) | `storage._is_real_mountpoint()` via `/proc/self/mountinfo` |
| Persistenz (öffentlich) | — | Dedizierter Public-Bucket `<user>/public_showcase_files` unter `/public_files` (`fuse hf-mount`); Fallback `/data/public_showcase_files/` | `storage.HFStorage._target()` + `public_mount_active` / `public_api_ready` |

**Referenzzeiten (gemessen auf dieser Instanz):**
- Blender 4.5.17 Tarball (361 MB) aus `/data/tools` → SHA256 + Multithread-Entpacken (`xz -T16`) + atomarer Swap: wenige Sekunden (statt 1-Thread-`tarfile`).
- Blender Cycles CPU: Trefoil/Monkey 512–800 px @ 16–32 Samples ≈ **1,3–2,6 s** (16 vCPUs). Bei 2048 Samples/komplexer Szene können es viele Minuten werden; Frames erscheinen erst nach dem Speichern. Exit 0 ohne Frame ist ein Fehler, kein fertiges Bild.
- SDXL-Turbo CPU-Preload: **~4,6 s warm** (Dateien im Page-Cache/HF-Cache) / **~14,4 s cold** (erster Download, 0 GPU-s).
- SDXL-Turbo GPU-Burst (1 freigegebener Test 512×512): **~4,07 s Wallzeit** bei **15 s reservierter** `duration`.

---

## 2. Warum `memory.current` kein Modell-Leak ist: Heap (`anon`) vs. Page-Cache (`file`)
Linux zählt in `/sys/fs/cgroup/memory.current` **beides**:
- **`anon` (anonyme Seiten / Heap):** Python-Objekte, PyTorch/diffusers-Tensoren im CPU-RAM, glibc-Arenen. Das ist der Wert, der beim Entladen von Modellen sinken muss.
- **`file` (Page-Cache):** Vom Kernel gecachte Dateizugriffe (z. B. gelesene `.safetensors` oder das 361-MB-Blender-Archiv).
  - Bleibt nach `unlink()` oder Modell-Unload zunächst sichtbar, wird aber **sofort vom Kernel zurückgefordert**, sobald Speicher gebraucht wird (`reclaimable`).
- **`slab` / `shmem`:** Kernel-Strukturen / Shared Memory.

Konsequenzen im Code:
- `limits.memory_breakdown()` liefert `anon_bytes`, `file_cache_bytes`, `reclaimable_cache_bytes`, `cgroup_free_bytes` und konservatives `hard_free_bytes = limit − (anon + slab + shmem)`.
- Der Task-Manager zeigt den RAM-Balken primär über **Heap (`anon`)**, den Datei-Cache separat als „freigebbar / reclaimable“.
- `available_container_ram_bytes(include_reclaimable=True)` darf für Preloads 80 % des freigebaren Datei-Caches mitrechnen, niemals fremde Host-RAM-Werte.
- `models.unload_image_models()` löst LoRAs/Hooks/Submodul-Referenzen, ruft zweimal `gc.collect()` und **`libc.malloc_trim(0)`** auf (gibt glibc-Arenen an das OS zurück) und meldet `heap_before_gib` → `heap_after_gib`.

---

## 3. Cold / Warm / Hot Runs
| `run_mode` | Bedeutung | Kosten |
|---|---|---|
| `cold` | Modell/Blender war nicht im RAM → Download/Entpacken + CPU-Load (`download_load_s > 0`) | **0 GPU-Sekunden** (reine CPU/Disk) |
| `warm` | Pipeline bereits im CPU-RAM-LRU-Cache (`AGENT_MAX_CACHED_MODELS`, Default `1`) bzw. Blender im `/tmp` + Page-Cache | **0 GPU-Sekunden** für Preload; nur Inferenz zählt |
| `hot` | Pipeline liegt bereits auf einer **Dedicated GPU** im VRAM (auf ZeroGPU außerhalb Bursts bewusst CPU-resident!) | Minimaler VRAM-Transfer (`vram_transfer_s ≈ 0`) |

Nach einem **Space-Neustart/Rebuild** ist `/tmp` leer → der erste Lauf ist immer `cold`. Der Bucket `/data` bleibt erhalten (Blender-Tarball in `tools/`, eigene Checkpoints in `modules/`).

---

Der UI-Not-Aus für laufende Jobs läuft `queue=False` (keine Wartezeit hinter langen Rendern), kann beim SIGTERM→SIGKILL-Gruppenstopp bis ca. 7 s blockieren. Task-Runner-Log-Orange ist Gradio-Live-/Queue-Anzeige, nicht Audit.

## 4. ZeroGPU-Kostenmodell & Doppel-Lock
- **Abrechnung:** ZeroGPU reserviert pro `@spaces.GPU`-Aufruf die angeforderte `duration` (Sekundenkontingent des jeweils authentifizierten HF-Users; PRO-Überziehung kann kostenpflichtig sein).
- **Dynamische Dauer:** `workers.estimate_image_duration` skaliert mit Megapixeln, Steps, Modellfamilie und bei Video mit `num_frames`; `estimate_command_duration` nutzt `min(timeout, AGENT_MAX_GPU_DURATION)` (Default `120 s`, Minimum `15 s`).
- **Doppel-Lock (serverseitig + clientseitig):**
  - UI/API: `session_unlock=True` **UND** `confirm_gpu=True` + `AGENT_ALLOW_GPU != 0`.
  - SDK/MCP: zusätzlich lokaler Guard `require_gpu_approval()` (`AGENT_CLIENT_ALLOW_GPU=0` sperrt lokal hart **vor** jedem Netzwerk-Call).
- **Wessen Quota zählt?**
  - Eingeloggter HF-User im Browser (`gr.LoginButton`) → dessen eigene HF-Quota (aus den OAuth-Request-Headern).
  - Agent per `AGENT_HF_TOKEN` / `X-Agent-Owner-Key` / `X-Agent-Signature` ohne User-OAuth → Owner-/Space-Kontingent → **niemals ohne explizite Freigabe des Owners!**
  - Anonyme Gäste → **0 GPU** (hart blockiert).

---

## 5. Gast-Caps im Showcase (`SHOWCASE_MODE` aktiv)
| Limit | Anonymer Besucher | Eingeloggter HF-Gast | Wo erzwungen |
|---|---|---|---|
| Erlaubte Tools | Nur Blender Cycles CPU | Nur Blender Cycles CPU / OPTIX / CUDA | `@guarded("blender_demo")` |
| Imports im Skript | `bpy`, `bmesh`, `math`, `mathutils`, `random` | identisch | `workers.validate_guest_blender_script()` (AST) |
| Verbotene Konstrukte | Dunder, `open`, `eval`, `exec`, `__import__`, `getattr`, Klassen/Lambda, `bpy.ops.render.render`, `open_mainfile`, `save_as_mainfile` | identisch | AST + `BLENDER_ENTRY` |
| Max. Skriptgröße | 8.192 Bytes | 8.192 Bytes | `guest_max_script_bytes` |
| Max. Samples | **8** (`AGENT_GUEST_ANON_MAX_SAMPLES`) | **32** (`AGENT_GUEST_AUTH_MAX_SAMPLES`) | `apply_guest_blender_caps` + Nach-`exec`-Enforce |
| Max. Kantenlänge | **256 px** (Seitenverhältnis bleibt) | **512 px** | Nach-`exec` skaliert `resolution_x/y` hart |
| Frames | genau **1** | genau **1** | `frame_start=frame_end=1` |
| Timeout | **30 s** CPU · 0 GPU | **90 s** CPU · **20 s** GPU (`AGENT_GUEST_AUTH_GPU_S`) | Prozessgruppen-Timeout |
| Parallelität / Rate | 1 globaler anonymer Slot + 10 s Cooldown pro Session | Queue-Limit (`concurrency_limit=2`) | `_ANON_ACTIVE_LOCK` / `_ANON_LAST_RUN` |
| Asset-ZIP / `.blend`-Save | Gesperrt / aus | Gesperrt / aus | `apply_guest_blender_caps` |

---

## 6. Storage-, Prozess- & UI-Grenzen
- **Prozesse:**
  - `ManagedProcess` schreibt `stdout.log`/`stderr.log` auf Disk statt RAM; UI/SDK-Tail auf letzte **14.000 Zeichen** (`TAIL_CHARS`).
  - Timeout: `SIGTERM` an die Prozessgruppe → bis **5 s** auf Ende aller lebenden Gruppenmitglieder warten → `SIGKILL` (+ bis 2 s Wait). Rückgabe `returncode=124`, `timed_out=True`, fertige Frames bleiben erhalten.
  - Hinweis HF-Container: PID 1 ist kein vollwertiger Sub-Reaper → bereits getötete verwaiste Enkel können kurz als **Zombie** stehen (0 CPU/RAM); der Runner wartet deshalb gezielt auf *lebende* (nicht-Zombie) Gruppenmitglieder.
- **Blender & Gallery:** Konsistentes Limit `OUTPUT_LIMIT = 24` für Gallery-Anzeige und Frame-Upload pro Job.
- **Delta-Sync & ZIP:**
  - `snapshot_manifest()` ignoriert `.git`, `__pycache__`, `.cache` und Symlinks.
  - ZIP nur für geänderte Dateien (bei aktivem `sync_prefix` nur `outputs/` bzw. Delta als `outputs_delta.zip`), maximal **500 Dateien / 512 MB** unkomprimiert – darüber liegen die Daten direkt im Sync-Prefix statt Riesen-ZIP.
  - ZIP-Uploads: absolute Pfade, `..`, Laufwerke, NUL und Symlinks (`S_IFLNK`) werden vor dem Entpacken abgelehnt.
- **Datei-Index & Baum (privat & öffentlich getrennt):**
  - Privat: `bucket_rules/index.json` hält bis zu **1.200** zuletzt geschriebene private Dateien (kein Voll-`rglob` über FUSE).
  - Öffentlich: `public_showcase_files/public_index.json` (= `public_index.json` im dedizierten Public-Bucket) hält bis zu **1.200** öffentliche Einträge; im API-Modus läuft Listing/Tree über `HfApi.list_bucket_tree` (Hub ≥ 2.6) statt nicht existierendem `list_bucket_files`.
  - Scan ohne Index: max. 4 Verzeichnisebenen (`_iter_target`), `list_outputs` 1–200 Zeilen (UI 80), `list_tree` max. 80 Einträge/Ordner, 250 gesamt, Tiefe 1–4.
- **Public-Bucket-Limits:**
  - Einzeldatei max. `AGENT_PUBLIC_MAX_FILE_MB` (Default **64 MB**, Bereich 1–512) für Publish, Upload & Delta-Sync.
  - Secret-Dateinamen (`.env*`, `id_rsa`/`id_ed25519`, `*.pem`/`*.key`/`*.p12`/`*.pfx`/`*.keystore`, `owner_identity.json`, `credentials*`) werden abgelehnt.
  - Private Quellen werden als `public_showcase_files/gallery/<sha8>_<name>` veröffentlicht (keine Owner-Ordnerstruktur öffentlich).
- **Job-Verlauf:** bis zu **200** Einträge pro Actor (`logs/jobs_<actor>.json`), für Gäste keine fremden Einträge.
- **Retention (`/cleanup_storage`):**
  - Default: `keep_last=30`, `max_age_hours=24`, `include_bucket=True`, **`confirm=False` = Dry-Run**.
  - Löscht nur Ordner mit strengem Job-Namensmuster `YYYYMMDD_HHMMSS_<kind>_<hex6>` unter `/tmp/agent_work`, `agent/`, `btmp/`.
  - Schützt immer aktive Jobs (`AGENT_JOB_DIR` in `/proc/*/environ`) sowie `home/`, `public_showcase_files/`, `backups/`, `tools/`, `modules/`, `docs/`, `bucket_rules/`.
- **Public-Retention (`/cleanup_public`, Owner/Agent):**
  - Default: `prefix="gallery/"`, `older_than_hours=0.0`, **`confirm=False` = Dry-Run**; ein explizit leeres `prefix=""` gilt als geschützte Bucket-Wurzel und wird abgelehnt.
  - Erlaubt nur `gallery/`, `pages/`, `uploads/`, `tmp/`, `agent/`, `btmp/` (Präfix oder Einzeldatei darunter); max. **200 Dateien pro Lauf**, keine Symlinks, kein `..`.
  - Schützt immer `manifest.json`, `index.html`, `public_index.json` und `steps/`; aktualisiert nach bestätigtem Löschen `public_index.json`.
- **Freiplatz-Vorprüfung:** `AGENT_MIN_FREE_GB` (Default `5 GB`); bei Unterschreitung lokale Auto-Retention (älter als 6 h, behalte letzte 10); harter Abbruch unter `max(1 GB, 40 % von min_free)`.
- **UI-Slider-Grenzen (werden serverseitig von Gradio validiert & lokal vom Client geprüft):**
  - `limit`: 5–100 (Schritt 5 in UI)
  - `width`/`height`: 256–2048 (Schritt 64)
  - `steps`: 1–50 · `guidance`: 0–15 (Schritt 0,5) · `num_frames`: 1–81 (Schritt 4 in UI; Inferenz-Cap 81)
  - `samples`: 1–2048 · `resolution_pct`: 10–200 (Schritt 10)
  - `timeout`: 10–600 (Schritt 10) · `keep_last` (Cleanup): 1–200 · `tree depth`: 1–4
  - `seed`: `-1` = Zufallsseed (0 … 2³¹−1)
- **Mailbox:** Proposal/Envelope ≤ **1 MB** (`canonical_json`), Receipt ≤ **250 KB**, Queue ≤ **50** Einträge im RAM (+ Kopie unter `agent/mailbox/<id>/`), Long-Poll gedeckelt auf **20 s** (`wait_s` 0–20).
- **Signatur-Nonce:** Zeitfenster **±120 s**, Nonce-Länge **16–128** Zeichen, Replay-Cache im RAM (nach Space-Neustart leer → für hochkritische Aktionen `AGENT_APPROVER_PUBKEY` regelmäßig rotieren).
