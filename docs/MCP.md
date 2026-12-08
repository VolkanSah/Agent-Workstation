# Universeller Client (`agent_client.py`) & MCP-Server (`mcp_server.py`)
<!-- Updated: 2026-12-07 13:13 UTC -->

Offene, vendor-neutrale Anbindung für beliebige MCP-kompatible Clients (MCP Python SDK **1.x `FastMCP`** und **2.x `MCPServer`**), Coding-/Shell-Agents und Python-Automatisierungen – **ohne OpenAI-SDKs**.

> **Zukünftiger Backend-Schnitt:** `docs/ROADMAP.md` beschreibt einen reinen Python-Jobkern mit unveränderlichem `JobSpec`, kurzen Gradio-Submit/Poll/Stop-Events und später einem lokalen/Docker-Adapter. Das ist **noch nicht implementiert**; die folgenden 34 APIs/30 Tools gelten für den aktuellen Stand. Entfernen der Gast-Compute-Funktionen darf bestehende Owner-API-Namen/Signaturen nicht ungeprüft brechen.

## 1. Installation & Konfiguration (lokal auf deiner Maschine)
```bash
pip install -r requirements-client.txt
# Für optionale lokale Ed25519-Signaturen (empfohlen):
pip install "cryptography>=42.0.0"

export AGENT_SPACE_ID="<INPUT_SPACE_ID>"     # '<owner>/<space>' ODER 'https://huggingface.co/spaces/<owner>/<space>'
export AGENT_LANG="de"                       # 'de' | 'en' (nur Texte; API-Parameter sind immer Englisch)
export AGENT_CLIENT_ALLOW_GPU="0"            # lokaler Hard-Stop VOR jedem Netzwerk-GPU-Call
export AGENT_DOWNLOAD_DIR="./studio_downloads"
```

### Authentifizierung – drei unterstützte Wege (Priorität: Ed25519 → OAuth im Browser → Owner-Key)
1. **Empfohlen für Agenten: Lokale Ed25519-Signatur (Space kennt nur deinen Public Key!)**
   ```bash
   # Einmalig lokal ein Schlüsselpaar erzeugen (Privkey bleibt NUR lokal, Datei 0600!):
   python3 - <<'PY'
   import base64, os
   from pathlib import Path
   from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
   from cryptography.hazmat.primitives.serialization import Encoding, PrivateFormat, PublicFormat, NoEncryption
   priv = Ed25519PrivateKey.generate()
   p = Path.home() / ".config" / "agent-workstation"
   p.mkdir(parents=True, exist_ok=True)
   kp = p / "approver_ed25519.seed"
   fd = os.open(kp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
   with os.fdopen(fd, "wb") as f:
       f.write(priv.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption()))
   print("Public Key für Space-Variable AGENT_APPROVER_PUBKEY:")
   print(base64.b64encode(priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode())
   PY
   ```
   - Im Space setzen: `AGENT_APPROVER_PUBKEY=<base64-public-key>` (öffentlich, unkritisch).
   - Lokal für SDK/MCP setzen: `export AGENT_APPROVER_PRIVKEY_PATH="$HOME/.config/agent-workstation/approver_ed25519.seed"`
   - `StudioClient` signiert jeden Call lokal (`domain`, `api`, `ts`, `nonce`, `body_sha256`) und sendet nur Signatur-Header – **niemals** den Privkey.
2. **Einfacher Fallback: `AGENT_OWNER_KEY`**
   - Im Space-Secret `AGENT_OWNER_KEY` ein zufälliges Passwort setzen; lokal `export AGENT_OWNER_KEY="<INPUT_OWNER_KEY>"`.
   - Wird als `X-Agent-Owner-Key` gesendet (zeitkonsistenter Vergleich, jederzeit im Space rotierbar).
3. **Privater Space / HF-Token:**
   - `export AGENT_HF_TOKEN="<INPUT_HF_TOKEN>"` (ermöglicht Zugriff auf private Spaces via `gradio_client`; für Owner-Rechte im Showcase zusätzlich Weg 1 oder 2 bzw. OAuth im Browser nutzen).

> **Lazy Connection:** `StudioClient()` und der MCP-Handshake (`initialize`, `tools/list`) bauen **keine** Netzwerkverbindung auf – erst der erste echte Tool-Call verbindet sich.

---

## 2. MCP-Server starten & einbinden
```bash
python3 mcp_server.py
# oder über die CLI:
python3 agent_client.py mcp
```
Fertige Vorlagen liegen in [`integrations/mcp_config.json`](../integrations/mcp_config.json) und [`integrations/mcp_config.project.json`](../integrations/mcp_config.project.json) (`<INPUT_...>` ersetzen):
```json
{
  "mcpServers": {
    "agent-workstation": {
      "command": "python3",
      "args": ["<INPUT_LOCAL_REPO_PATH>/mcp_server.py"],
      "cwd": "<INPUT_LOCAL_REPO_PATH>",
      "env": {
        "AGENT_SPACE_ID": "<INPUT_SPACE_ID>",
        "AGENT_APPROVER_PRIVKEY_PATH": "<INPUT_LOCAL_PRIVKEY_PATH>",
        "AGENT_CLIENT_ALLOW_GPU": "0",
        "AGENT_LANG": "de"
      },
      "timeout": 300000
    }
  }
}
```
**Stdio-Härtung:** `stdout` transportiert ausschließlich JSON-RPC. Sämtliche Bibliotheks-Ausgaben werden auf `stderr` umgeleitet. Fachliche Fehler (`StudioClientError`, GPU-Sperre, fehlende Datei) werden als `ToolError` unmaskiert an den aufrufenden Agenten durchgereicht (statt generischem *UnexpectedToolError* in MCP 2.x).

---

## 3. Alle 30 MCP-Tools (Servername: `agent-workstation`)

### System, Task-Manager & Agent↔Browser-Jobs (CPU, 0 GPU-s)
| Tool | Zweck |
|---|---|
| `studio_health(session_unlock=False)` | Rollen-/Runtime-Modus, Container-Quotas, Heap vs. Cache, Storage (Owner) |
| `studio_task_manager(only_workloads=False, sort_by="category", limit=25, category="all")` | Kategorisierte Prozesse (`system`/`app`/`tools`/`ai`), PSS, `anon`-Heap vs. `file`-Cache, eigene laufende Jobs |
| `studio_list_processes(only_workloads=False, sort_by="category", limit=40, category="all")` | Prozessliste (Gäste ohne fremde Cmdlines) |
| `studio_kill_process(pid, signal_name="SIGTERM", confirm=False)` | Owner-Kill mit Schutz für PID 1, Server & `hf-mount` |
| `studio_my_jobs()` | Laufende & letzte Jobs **deiner** Identität (Owner sieht Browser- + Agent-Jobs) |
| `studio_attach_job(job_id)` | Live-Log & Fortschritt eines eigenen laufenden Jobs (auch aus dem Browser gestartet) |
| `studio_stop_job(job_id, confirm=False)` | Stoppt die komplette Prozessgruppe des eigenen Jobs (SIGTERM → 5 s → SIGKILL). Browser-Stop-Button läuft ohne Queue, API-Confirm und Actor-Registry-Prüfung bleiben erhalten. |

### Dynamische Modelle, Bild & Video
| Tool | Kosten | Zweck |
|---|---|---|
| `studio_inspect_model(model_id, family_hint="")` | CPU | Liest `model_index.json` + Safetensors-Größen: `pipeline_class`, `modality` (`image`/`video`), `weight_gb`, `est_ram_gb` |
| `studio_preload_model(model_id, loras=None, family_hint="")` | CPU (0 GPU-s) | Lädt auf CPU mit RAM-Guard + LRU (`run_mode`: `cold`/`warm`/`hot`) |
| `studio_unload_models()` | CPU | Entlädt Modelle/LoRAs, `gc` + `malloc_trim`, meldet `heap_before_gib` → `heap_after_gib` |
| `studio_generate_image(prompt, ..., session_unlock=False, confirm_gpu=False, loras=None, filter_name="default", save_local=False, family_hint="", num_frames=17)` | **GPU** | Bild **oder Video** (Wan & Co.); gibt 384-px-Poster/Thumb + URI zurück |

**Typischer Ablauf für ein beliebiges Modell (z. B. Wan-Video oder FLUX):**
1. `studio_inspect_model("Wan-AI/Wan2.1-T2V-1.3B-Diffusers")` → prüft Klasse, Modalität & RAM.
2. `studio_preload_model("Wan-AI/Wan2.1-T2V-1.3B-Diffusers")` → `cold` CPU-Load (0 GPU-s).
3. **Nutzer explizit um GPU-Freigabe fragen** (inkl. erwarteter Dauer!).
4. Mit Freigabe: `studio_generate_image(..., session_unlock=True, confirm_gpu=True, num_frames=17)`.
5. Ergebnis: `ImageContent` (384-px-JPEG-Poster) + JSON mit `modality="video"`, `run_mode`, `uri` (`hf://buckets/...`), `remote_path`, `durable_prefix`, `workarounds`.
6. Volles MP4/PNG nur bei Bedarf: `studio_fetch_file(remote_path=...)` oder `save_local=True`.

**Single-File & LoRAs (Owner-only):**
- Single-File: `model_id="owner/repo::checkpoints/model.safetensors"`, HF-URL (`.../resolve/main/x.safetensors`) oder Bucket-Pfad `"modules/checkpoints/x.safetensors"`.
- LoRA-Stacking: `loras=[{"source": "modules/loras/detail.safetensors", "scale": 0.8}, {"source": "owner/lora-repo::style.safetensors", "scale": 0.5}]` (max. 4, `scale` 0–2).
- Filter: `modules/filters/<name>.json` (`{"enabled": true, "block_regex": [...]}`) vor dem Rendern; optional `modules/filters/image_filter.py` mit `check_image(pil_image) -> (bool, reason)` nach dem Rendern, vor jeder Speicherung/Anzeige.

### Blender & Task-Runner
| Tool | Kosten | Rückgabe / Verhalten |
|---|---|---|
| `studio_install_blender()` | CPU | SHA256-geprüft, `xz -T<cpus>`, atomarer Swap nach `/tmp/blender` |
| `studio_blender_render(script_code="", script_path=None, assets_zip=None, samples=32, device="CPU", ..., collect_metrics=False, save_local=False)` | CPU / **GPU** | Live-Stream serverseitig; liefert 384-px-JPEG-Thumb (`ImageContent`) + JSON mit URI, `workarounds`, `metrics`. Erst ein gespeicherter Frame zählt als Erfolg (`meta.status=error` bei 0 Frames, auch falls Exit 0); 1-KB-ZIP kann nur Skript enthalten. |
| `studio_run_cpu(command, files_zip=None, timeout=120, sync_prefix="", collect_metrics=False)` | CPU | Allowlist-Env, Gruppen-Timeout (`exit_code=124` + Teil-Log), Delta-Sync |
| `studio_run_gpu(command, files_zip=None, timeout=30, sync_prefix="", session_unlock=False, confirm_gpu=False, collect_metrics=False)` | **GPU** | Doppel-Lock, Duration = `min(timeout, AGENT_MAX_GPU_DURATION)` |

### Dateien, Showcase & Retention (CPU)
| Tool | Zweck |
|---|---|
| `studio_list_files(prefix="home/owner/")` | Privat: `bucket_rules/index.json` · Public: `public_index.json` (Gast nur `public_showcase_files/` + eigenes Home) |
| `studio_list_tree(prefix="", depth=2)` | Linux-artiger Baum über privaten Bucket (`/data`) & Public-Bucket (`/public_files`) |
| `studio_fetch_file(remote_path, dest=None)` | Lädt Datei lokal herunter (akzeptiert `public_showcase_files/<key>`, `hf://buckets/<user>/public_showcase_files/<key>` und private Owner-Pfade) |
| `studio_publish_file(remote_path, make_public=True)` | Owner/Agent: kopiert deterministisch nach `public_showcase_files/gallery/<sha8>_<name>` in den Public-Bucket bzw. entfernt sie (Secret-Namen & >64 MB blockiert) |
| `studio_cleanup_storage(keep_last=30, max_age_hours=24.0, include_bucket=True, confirm=False)` | Owner/Agent: **Default Dry-Run** für `/tmp` + privat `agent/`/`btmp/`; rührt `public_showcase_files/` & Stammordner nie an |
| `studio_cleanup_public(prefix="gallery/", older_than_hours=0.0, confirm=False)` | Owner/Agent: **Default Dry-Run** im Public-Bucket (`gallery/`, `pages/`, `uploads/`, `tmp/`, `agent/`, `btmp/`, max. 200/Lauf); `manifest.json`, `index.html`, `steps/` immer geschützt |
| `studio_showcase_content(step=0)` | Öffentlicher Tutorial-Schritt + Gast-Limits |
| `studio_list_jobs(sync=False)` | Eigener Job-Verlauf (für Gäste keine fremden Prompts/URIs) |

### Einstellungen, Backup & lokale Worker-Mailbox (Owner)
| Tool | Zweck |
|---|---|
| `studio_reload_settings()` | Liest persistierte Owner-Config (11 Settings) |
| `studio_save_settings(**overrides)` | Partielles Update – nicht gesetzte Keys bleiben unverändert |
| `studio_export_backup(dest=None)` | ZIP (Config + History + `AGENTS.md` + Manifest, **ohne Secrets**) + Kopie unter `backups/<ts>/` |
| `studio_import_backup(file_path)` | Stellt Backup wieder her |
| `studio_propose_job(proposal)` | Legt Proposal (`{"worker": "<id>", ...}`, ≤ 1 MB) in der Space-Mailbox ab – rührt keine lokalen Dateien an |
| `studio_get_proposal(proposal_id)` | Lädt Proposal für lokales Diff-Review / Signatur oder prüft Worker-Ergebnis/Receipt |
| `studio_submit_signed_envelope(proposal_id, envelope)` | Legt das **lokal** vom Approval-Tool signierte `{"job": ..., "signature": ...}` für den Worker bereit |

*(Dein lokaler Worker spricht direkt `/poll_signed_job(worker, wait_s)` und `/report_job_result(proposal_id, status, job_sha256, receipt_json)` mit `Authorization: Bearer <AGENT_WORKER_TOKEN>` über `gradio_client` an – siehe `docs/SECURITY.md` für die Härtungsanforderungen.)*

---

## 4. Python-SDK (`StudioClient`) & CLI
```python
from agent_client import StudioClient

sc = StudioClient()  # nutzt AGENT_SPACE_ID + Ed25519 / AGENT_OWNER_KEY / Token
print(sc.health()["gpu_lock"])
print(sc.inspect_model("black-forest-labs/FLUX.1-schnell"))
r = sc.run_cpu("python3 --version && echo vCPUs=$AGENT_EFFECTIVE_CPUS", collect_metrics=True)
print(r["exit_code"], r["stdout"], r["workarounds"], r["metrics"])
```

CLI-Auswahl (jeder Befehl unterstützt `--json` sowie global `--space`, `--lang`, `--download-dir`):
```bash
python3 agent_client.py health --json
python3 agent_client.py top --category ai --json
python3 agent_client.py cpu "echo OMP=$OMP_NUM_THREADS" --metrics --json
python3 agent_client.py cpu "python3 train.py" --sync-prefix home/owner/workspaces/demo --json
python3 agent_client.py blender --samples 32 --json                  # CPU = 0 GPU-Kosten
python3 agent_client.py files public_showcase_files/
python3 agent_client.py tree --depth 2
python3 agent_client.py cleanup --json                               # Dry-Run!
python3 agent_client.py cleanup --keep-last 10 --confirm --json      # echtes Aufräumen (privat)
python3 agent_client.py cleanup-public --prefix gallery/ --json      # Public-Bucket Dry-Run!
python3 agent_client.py cleanup-public --prefix pages/ --older-than-hours 24 --confirm --json
python3 agent_client.py publish home/owner/blender/<job>/frame_0001.png
python3 agent_client.py preload stabilityai/sdxl-turbo               # CPU (0 GPU-s)
# NUR nach expliziter Nutzerfreigabe und mit AGENT_CLIENT_ALLOW_GPU=1:
python3 agent_client.py image "brass pocket watch" --confirm-gpu --json
```

## 5. Rückgabe-Konventionen (Gradio 6)
- **Dataframes:** kommen als `{"headers": [...], "data": [[...]]}` → `StudioClient` wandelt sie positionsbasiert in Dicts um (unabhängig von DE/EN-Spaltentiteln). Prozesse unterstützen 12 Spalten (neu: `category`, `pss_mib`, `actor`) und alte 10-Spalten-Server.
- **Generator-Endpunkte:** `/blender_render`, `/run_cpu`, `/run_gpu` streamen Zwischenstände in der UI; `gradio_client.predict()` liefert automatisch das **finale** Tupel (`blender`: 5 Outputs, `run_*`: 4 Outputs).
- **Medien über MCP:** Standardmäßig nur 384-px-JPEG (`ImageContent`) + JSON mit `hf://buckets/...`-URI & `fetch_hint` – keine Vollbild-/MP4-Bytes im MCP-Kontext (spart Tokens, RAM & Bandbreite).
