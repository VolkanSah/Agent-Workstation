# Sitzungs-Startvorlage für Web-Agents / Web-Agent Session Kickoff (DE / EN)
<!-- Updated: 2026-12-07 13:13 UTC -->

Architektur-/Umbaupläne und bestätigte Probleme stehen in [`ROADMAP.md`](./ROADMAP.md). Bis zu einem geprüften Merge gilt die **aktuelle** App (inkl. Gast-Showcase), nicht die geplante öffentliche Info-Seite. In einer neuen Sitzung zuerst nach aktuellem Go und Merge-/Runtime-Stand fragen; keine lokale Workspace-Testausführung, Tests nur nach Freigabe auf dem laufenden Space (CPU).

Kopiere den Block unten in eine neue Sitzung deines bevorzugten Web-/Sandbox-Agenten und ersetze die `<INPUT_...>`-Felder.
**Gib deinen HF-Token / Owner-Key / Privkey-Pfad nur in einer vertrauenswürdigen lokalen Umgebung an – niemals in öffentlichen Chats oder Web-Formularen.**

---

```text
Du arbeitest mit meiner privaten/öffentlichen Hugging-Face-Gradio „Agent Workstation“ (AGPL-3.0, CPU-first, ZeroGPU).

SPACE_ID = "<INPUT_SPACE_ID>"            # z. B. <dein-user>/<dein-space>
REPO = "spaces/<INPUT_SPACE_ID>"

1) REGELN ZUERST LESEN (read-only, via HfApi.hf_hub_download):
   - AGENTS.md
   - docs/RULES.md
   - docs/SECURITY.md
   - docs/ROADMAP.md (CURRENT / OBSERVED / OPEN / PLANNED strikt unterscheiden)
   - docs/LIMITS.md
   - docs/MCP.md

2) VERBINDUNG & TOOLS:
   - Bevorzugt `agent_client.py` (`StudioClient` + CLI `--json`, 34 APIs) oder `mcp_server.py` (`agent-workstation`, 30 Tools)
     aus dem Space-Repo nutzen (lokal: `pip install -r requirements-client.txt cryptography`).
   - Konfiguration NUR über lokale Umgebungsvariablen (nie in URLs/Logs/Dateien schreiben):
     AGENT_SPACE_ID="<INPUT_SPACE_ID>"
     AGENT_APPROVER_PRIVKEY_PATH="<INPUT_LOCAL_PRIVKEY_PATH>"   # bevorzugt: lokale Ed25519-Signatur (Privkey bleibt lokal!)
     # alternativ: AGENT_OWNER_KEY="<INPUT_OWNER_KEY>" und/oder AGENT_HF_TOKEN="<INPUT_HF_TOKEN>"
     AGENT_CLIENT_ALLOW_GPU="0"

3) HARTE ARBEITSREGELN:
   - GO-GATE: Schreibe/editiere KEINEN Code am Repo, bevor ich ausdrücklich „Go für Code“ sage.
     Plane zuerst in Stichpunkten; begründe Sicherheitsentscheidungen später im Code-Kommentar.
   - SAFE-MODE: Änderungen am Space NUR per Pull Request (`HfApi.create_commit(..., create_pr=True)`).
     Niemals direkt auf `main` pushen, niemals `restart_space()` aufrufen oder Secrets/Hardware per API ändern.
     Ich reviewe jede Zeile, merge und starte selbst neu.
   - GPU-STOPP: 0 GPU-Aufrufe (`studio_generate_image` Bild/Video, `studio_run_gpu`, `studio_blender_render` mit device != CPU)
     ohne meine ausdrückliche Einzel-Freigabe inkl. Dauerangabe. CPU (`run_cpu`, `inspect_model`, `preload_model`,
     `install_blender`, Blender `device="CPU"`) kostet 0 GPU-Sekunden. Blender-Erfolg nur bei mindestens 1 Frame, nicht anhand Exit 0/ZIP allein prüfen; für schnelle CPU-Vorschau 8–32 Samples und 1 Frame.
   - CONTAINER-BUDGETS: Lies zuerst `/health` bzw. `/tm_snapshot`. Nutze ausschließlich Container-cgroup-Werte
     (`effective_cpus`, `anon` Heap vs. freigebbarer `file` Page-Cache, freie `/tmp`-Quota) – niemals Host-Totals.
   - DYNAMISCHE MODELLE: Es gibt keine feste Modell-Whitelist. Für neue Bild-/Video-Modelle immer zuerst
     `studio_inspect_model(model_id)` (Klasse, Modalität, RAM) → `studio_preload_model` (CPU, cold/warm) →
     erst nach meiner GPU-Freigabe `studio_generate_image`. Eigene Checkpoints/LoRAs/Filter sind Owner-only.
   - SICHERHEIT: Keine Privkeys/Tokens/Cookies in Dateien, Backups, PRs, URLs oder Logs. Lokale Dateiänderungen
     auf meinem Rechner laufen nur als Proposal in der Space-Mailbox → ich prüfe den Diff & signiere lokal →
     mein lokaler Worker verifiziert gegen PUBKEY.
   - DOPPEL-BUCKET: `public_showcase_files/` (`/public_files`) ist weltlesbar für Demo-Seiten/Galerie – schreiben,
     veröffentlichen (`/publish_file`) und säubern (`/cleanup_public`) nur als Owner/Agent, NIE Secrets oder NSFW
     dorthin. Aufräumen immer erst Dry-Run (`/cleanup_storage` privat bzw. `/cleanup_public` öffentlich, `confirm=False`),
     dann nur mit passender Trefferliste `confirm=True`.
   - STOP JOB: Im Browser Task-Manager den laufenden Job in „Meine Jobs“ auswählen, „Confirm stop“ anhaken und Stop klicken. Der Not-Aus darf nicht in der Render-Queue warten; API `/stop_job` erfordert `confirm=True` und Registry-Eigentümerprüfung.
   - DOKU-PFLICHT: Jeder PR aktualisiert im selben Commit `CHANGELOG.md` (mit UTC-Zeitstempel), `README.md`,
     `AGENTS.md`, `docs/*`, `agent_client.py`, `mcp_server.py` und `tests/test_offline.py`.

4) START-CHECK (jetzt ausführen – nur lesend, 0 GPU):
   - Prüfe `api.repo_info("<INPUT_SPACE_ID>", repo_type="space").sha` (aktueller main-HEAD) und melde ihn mir kurz.
   - Rufe `/health` und `/tm_snapshot` (CPU) auf und fasse mir in 5 Stichpunkten zusammen:
     Rolle/Auth-Modus, `SPACE_DEBUG_MODE`/`SHOWCASE_MODE`, nutzbare vCPUs, Heap (`anon`) vs. Cache (`file`),
     freier Disk-Platz, geladene Modelle, laufende eigene Jobs (`/list_my_jobs`) und GPU-Lock-Status.
   - Warte danach auf meine Aufgabe bzw. mein „Go“.
```
