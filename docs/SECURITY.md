# Sicherheitsarchitektur & Vertrauensgrenzen / Security & Trust Boundaries
<!-- Updated: 2026-12-07 13:13 UTC -->

Dieses Dokument beschreibt **ohne Schönfärberei**, was der Space schützt – und wo die Grenzen liegen.

> **Roadmap, noch keine Schutzwirkung:** `docs/ROADMAP.md` beschreibt den geplanten Wegfall interaktiver Gast-Compute-Funktionen zugunsten eines optionalen Public-Infobereichs (`showcase.py`). Bis zu einem eigenen geprüften Code-PR gelten sämtliche folgenden **aktuellen** Gast-Sandbox-/Quota-Regeln unverändert. Docker braucht ausdrücklich eine eigene Auth-Strategie; fehlendes HF-OAuth darf niemals Owner bedeuten. Public-Bucket und private Mounts nicht automatisch ändern oder löschen.

## 1. Drei Vertrauensdomänen / Three trust domains

```text
Agent ──propose──▶ Space (Mailbox + Compute, KEIN PRIVKEY) ◀──poll── Lokaler Worker (nur PUBKEY + WORKER_TOKEN)
                      ▲                                          │
                      │ signiertes Envelope bereitstellen        │ Verify → Staging → Apply → Receipt
                      ▼                                          ▼
              Approval-Tool (LOKAL, PRIVKEY) ◀── User prüft Unified-Diff → signiert lokal
```

1. **HF Space (semi-trusted Compute & Mailbox):**
   - Kann CPU/GPU-Zeit des Spaces verbrauchen (gebremst durch `AGENT_ALLOW_GPU`, Duration-Caps, Doppel-Lock, Gast-Caps).
   - Hält **keinen** privaten Signaturschlüssel. Selbst ein vollständig kompromittierter Space kann **keine** lokalen Dateien auf dem Rechner des Owners autorisieren und keinen wiederverwendbaren Privkey entwenden.
   - **Ehrliche Grenze:** Wer beliebigen Code im *Hauptprozess* des Spaces austauschen kann, kontrolliert diesen Space-Prozess. Darum gilt: Änderungen am Space-Code nur per **PR + manuellem Review** durch den Owner; der `AGENT_HF_TOKEN` im Space hat **keine** globalen/Billing-Rechte (nur Space/Bucket/Dataset), sodass ein kompromittierter Space weder Abrechnung noch andere Repos/Accounts verändern kann.
2. **Lokales Approval-Tool (höchstes Vertrauen):**
   - Einziger Ort mit `PRIVKEY` (Ed25519). Zeigt vor jeder Signatur den echten lokalen Unified-Diff, Pfadliste, Bytegrößen und TTL.
   - Signiert zweck- und hash-gebunden: `domain`, `v`, `id`/`proposal_id`, `proposal_sha256`, `worker`, `iat`, `exp`, `ops`.
3. **Lokaler Worker (gehärteter Ausführer):**
   - Kennt nur `APPROVER_PUBKEY` (+ eigenen Worker-Key für Execution-Receipts, getrennt vom Approver-Key).
   - Lehnt unsignierte, abgelaufene, falsch adressierte, wiederverwendete oder pfadflüchtende Envelopes ab – selbst wenn der Space kompromittiert ist.

---

## 2. Browser- & API-Authentifizierung (verifiziert gegen Gradio 6.33.0)

### Warum nicht `request.username`?
- In Gradio wird `request.username` **nur bei `auth=` (Basic-Auth)** befüllt – bei HF-OAuth bleibt es leer.
- HF-OAuth liefert `gr.OAuthProfile` (ein `dict`-Subclass aus HF-OIDC-Userinfo):
  - `profile.username` = `profile["preferred_username"]`
  - `profile["sub"]` = stabile HF-User-ID

### Owner-Prüfung pro Aufruf (Prioritäten)
1. **Lokale Ed25519-Agent-Signatur** (wenn `AGENT_APPROVER_PUBKEY` gesetzt und `X-Agent-Signature` vorhanden):
   - Signierte Nachricht (`runtime_config.agent_signing_payload`):
     ```json
     {"actor":"owner","api":"<api_name>","body_sha256":"<hex>","domain":"agent-workstation/space-api/v1","nonce":"<urlsafe>","ts":<unix_int>}
     ```
   - Kanonisch: `json.dumps(..., sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)`.
   - Prüfung: `abs(now - ts) <= 120 s`, Nonce-Länge 16–128, **Nonce-Replay-Cache** im RAM, Ed25519-Verify gegen `AGENT_APPROVER_PUBKEY`.
   - Versteckte UI-Listener ohne öffentlichen `api_name` akzeptieren keine Agent-Signaturen (nur Browser-OAuth).
2. **HF-OIDC `sub` (Browser):**
   - Wenn `AGENT_OWNER_SUB` gesetzt → exakter `hmac.compare_digest` gegen `profile["sub"]`.
   - Sonst: `bucket_rules/owner_identity.json`. Existiert noch kein Pin und `preferred_username == SPACE_AUTHOR_NAME`, wird `sub` einmalig atomar (`O_EXCL`, `0600`, `fsync`) gepinnt (**TOFU** über verifiziertes HF-OIDC).
   - **Konsequenz:** Ein späterer Account mit recyceltem Owner-Usernamen hat eine andere `sub` → bleibt Gast. Ein echter Owner mit umbenanntem Usernamen behält seine `sub` → bleibt Owner.
3. **Optionaler `AGENT_OWNER_KEY` (Fallback):**
   - `X-Agent-Owner-Key: <key>` (oder `Authorization: Owner <key>`), zeitkonsistenter Vergleich via `hmac.compare_digest`.
   - Jederzeit im Space-Secret rotierbar. Empfehlung für öffentliche Dauer-Showcases: Ed25519 bevorzugen.

### Rollen & Rechte (serverseitig erzwungen)
| Fähigkeit | Owner | HF-Gast (Showcase) | Anonymer Besucher (Showcase) |
|---|---|---|---|
| `public_showcase_files/` + Tutorial lesen | Ja | Ja | Ja |
| Eigenes Gast-Home lesen | — | Ja (`home/users/<sub_hash>/`) | — |
| Private Owner-Pfade/Config/History lesen | Ja | **Nein** (`AccessDeniedError` + Audit) | **Nein** |
| Blender Cycles (CPU) | Unbegrenzt (Server-Guards) | ≤ 32 Samples, ≤ 512 px, 1 Frame, ≤ 90 s | ≤ 8 Samples, ≤ 256 px, 1 Frame, ≤ 30 s, 10 s Cooldown, 1 Slot |
| Blender Cycles (OPTIX/CUDA GPU) | Doppel-Lock + `AGENT_ALLOW_GPU` | Nur mit `confirm_gpu` + `session_unlock`, ≤ 20 s – **eigene HF-Quota** | **Nein** (schützt Owner-Quota) |
| Shell (`/run_cpu`, `/run_gpu`), Modell-Laden | Ja | **Nein** (außer explizitem `AGENT_GUEST_CAN_EXECUTE=1`) | **Nein** |
| Settings, Backup, `/cleanup_storage`, `/cleanup_public`, `/publish_file`, Kill fremder PID | Ja (auch Agent via Ed25519 / Owner-Key) | **Nein** (Kill nur eigene Gast-Prozesse falls erlaubt) | **Nein** |
| Instanz-Tabelle (`SHOW_USER_INSTANCE_IN_UI`) | Nur wenn `true`/`dev`-Default | **Nein** | **Nein** |

**Wichtig:** Auch bei `SPACE_DEBUG_MODE=true/dev` oder `SHOWCASE_MODE=false` bleiben Shell/Modelle/Admin-Funktionen für Nicht-Owner gesperrt. Die Modi steuern **Sichtbarkeit von Diagnosedaten**, niemals implizite Gast-Rechte.

---

## 3. Jeder Gradio-Listener ist eine API
- `api_name=False` und `show_api=False` verstecken Endpunkte nur in der Doku – `gradio_client` kann Listener über ihren Funktionsindex ansprechen.
- `security_guard.guarded(...)` umhüllt **jeden** Listener (`demo.load`, `Timer.tick`, `Dataframe.select`, `Checkbox.change`, Buttons, Mailbox). Der `Stop Job`-UI-Listener darf queue-frei sein, muss aber den bereits verifizierten Actor an `jobregistry.stop_job()` übergeben; Registry-PGID-/Eigentümerprüfung, Confirm und Audit dürfen nicht umgangen werden.
- **Generator-Sicherheit:** Live-Log-Generatoren werden mit echtem Generator-Wrapper (`yield from`) umhüllt, damit `inspect.isgeneratorfunction` erhalten bleibt.
- **Keine Rolle in `gr.State`:** Rollen werden pro Aufruf aus `gr.OAuthProfile` + `gr.Request` frisch abgeleitet.
- **Fail-closed bei Fehlern:** Jede Exception in der Profil-/Auth-Auswertung liefert `VISITOR_ACTOR`. Schlägt `on_load` fehl, liefert `_guest_load_fallback()` unsichtbare Owner-Controls und öffentliche Default-Werte.

## 4. Fail-closed initialer Build (kein `/config`-Leak)
- `with gr.Blocks()` wird einmal pro Server-Prozess gebaut. Statische `value=` landen im initialen `/config`-JSON aller Besucher.
- Darum nutzt der Build ausschließlich `PUBLIC_BOOT_CFG = dict(DEFAULT_CONFIG)`; Owner-Tabs, Kill-Controls, Publish, Cleanup und Debug-JSON starten mit `visible=False`.
- Erst `demo.load(on_load)` schaltet nach Profil-Verifikation private Werte & Sichtbarkeiten frei.
- Der Offline-Test `test_initial_config_leaks_zero_private_owner_values` prüft, dass private Testwerte aus `STATE["cfg"]` **nicht** in `json.dumps(demo.config)` auftauchen.

## 5. Zugriffs-Audit ohne personenbezogene Payloads
- Verweigerte Zugriffe (`access_denied`) speichern ausschließlich:
  `{"ts", "event": "access_denied", "handler", "role", "actor_hash": "<sha256[:12]>", "reason"}`
- **Niemals** gespeichert: Prompts, Befehle, Dateiinhalte, IPs, Cookies, rohe fremde HF-Usernamen, Tokens oder Signaturen.
- Sichtbar nur für Owner in `SPACE_DEBUG_MODE=dev` (`/health → access_audit_tail`).

## 6. Secrets, Kindprozesse & Log-Scrubbing
- `app.py` ruft als Einziges `bootstrap_from_env()` auf → kopiert sensible Werte in `SecretBox` (RAM-only, `repr()` zeigt nur Schlüsselnamen) und entfernt App-Secrets aus `os.environ`.
- HF-/Gradio-Interna (`SPACE_SIGNING_SECRET`, `OAUTH_CLIENT_SECRET`, …) bleiben für Gradiodienste im Hauptprozess erhalten, stehen aber ebenfalls im Scrubber.
- `limits.build_child_env()` baut Subprozess-Umgebungen ausschließlich aus einer Allowlist (`PATH`, `LANG`, eigenes `HOME`/`TMPDIR`, Thread-Limits, `AGENT_ACTOR_ID`, `AGENT_JOB_DIR`, `AGENT_WORKSPACE`). Übergabe sensibler Keys in `extra` wirft `ValueError`.
- `runtime_config.scrub()` maskiert alle bekannten Secret-Literale (Länge ≥ 6), `hf_[A-Za-z0-9]{20,}`, `Bearer …` und Auth-Header vor jeder UI-/Datei-/Log-Ausgabe.

## 7. Doppel-Bucket-Trennung: privat `/data` vs. öffentlich `/public_files`
- **Vertrauensgrenze:** Alles im Public-Bucket (`<user>/public_showcase_files`, Mount `/public_files`) ist **weltlesbar ohne Token** (`HTTP 200` anonym). Der private Bucket (`/data`) antwortet anonym mit `401`.
- **Strikte Auswahl im Bootstrap:** Fine-Grained-`whoami()` liefert Scopes alphabetisch – `<user>/public_showcase_files` steht oft **vor** `<user>/<space>`. `HFStorage` wählt private Buckets deshalb niemals über Blattname `public_showcase_files`, bevorzugt `HF_SPACE_ID` unter den privaten Scopes und löst den Public-Bucket separat (`AGENT_PUBLIC_BUCKET_ID` → Public-Scope → Präfix-Fallback).
- **Keine Sichtbarkeits-Mutation:** Die App legt niemals ungefragt Public-Buckets an und ruft nie `update_bucket_settings`/Sichtbarkeitswechsel auf. Fehlt `/public_files`, liest `_ensure_remote()` nur `bucket_info()`; sonst greift `/data/public_showcase_files/`.
- **Schreiben nur über Owner-geguardete App-Pfade:**
  - Gäste bekommen über `check_actor_path(..., write=True)` immer `AccessDeniedError` auf Public-Pfaden (und überall außerhalb ihres eigenen Home).
  - `/publish_file` bildet private Quellen deterministisch auf `public_showcase_files/gallery/<sha8>_<name>` ab → keine `home/owner/...`-Ordnerstruktur im öffentlichen Listing, keine Kollision zwischen zwei `frame_0001.png`, exaktes Unpublish.
  - `PUBLIC_SECRET_NAME_RE` blockiert offensichtliche Secret-Dateien (`.env*`, `id_rsa`/`id_ed25519`, `*.pem`/`*.key`/`*.p12`, `owner_identity.json`, `credentials*`) bei Publish **und** direktem Public-Upload/Sync; `AGENT_PUBLIC_MAX_FILE_MB` (Default 64 MB) begrenzt Einzeldateien. Atomare `.part` + `os.replace`-Writes verhindern halb sichtbare Dateien.
  - `/cleanup_storage` fasst `public_showcase_files/` **nie** an. `/cleanup_public` (Owner/Agent, `can_admin`) ist standardmäßig Dry-Run, erlaubt nur `gallery/`, `pages/`, `uploads/`, `tmp/`, `agent/`, `btmp/`, max. 200 Dateien/Lauf und lässt `manifest.json`, `index.html`, `public_index.json`, `steps/` sowie die Bucket-Wurzel unantastbar.
  - **Inhaltliche Pflicht bleibt beim Owner/Agenten:** Technische Guards erkennen keine NSFW-Bilder – unzensierte Checkpoints/Outputs gehören niemals in den öffentlichen Bucket (HF-ToS).

## 8. Showcase-Gast-Sandbox (Blender) – drei Schichten
- **Warum eine Schicht allein nicht reicht:**
  - Env-Säuberung verhindert Token-Diebstahl im Kindprozess, aber weder 8K-Renders noch Schreibzugriffe desselben Container-Users auf `/public_files` oder Lesen aus `/data`.
  - Reine Nach-`exec`-Erzwingung verhindert keinen 8K-Render oder Export, den das Skript *vorher* selbst auslöst.
  - Eine reine Literal-Sperrliste (`bpy.ops.render.render`) lässt sich über Aliase (`from bpy import ops`, `r = b.ops.render`) oder `bpy.data.images.load` / `image.save_render` / `bpy.data.libraries.write` umgehen.
- **Schicht 1 – AST-Allowlist + Alias-Auflösung (`validate_guest_blender_script`):**
  - Imports nur `bpy`, `bmesh`, `math`, `mathutils`, `random` (kein `*`); Auflösung einfacher Aliase über Import & Zuweisung (Fixpunkt).
  - `bpy.ops.*` nur aus Szenebau-Gruppen (`mesh.`, `object.`, `curve.`, `surface.`, `metaball.`, `armature.`, `lattice.`, `material.`, `world.`, `node.`, `transform.`, `scene.`, `uv.`, `pose.`, `anim.`, `grease_pencil.`, `gpencil.`, `font.` außer `font.open`); `wm.*`, `render.*`, `script.*`, `text.*`, `preferences.*`, `image.save*`, `export*`/`import*` sind per Default dicht – auch beim bloßen Aliasen der Gruppe.
  - Gesperrte Attribute/Namespaces: `load`, `open`, `save*`, `write`, `libraries`, `pack_all`/`unpack_all`, `timers`, `driver_namespace`, `handlers`, `mro`, `as_pointer`, `load_library`, `bpy.app`, `bpy.types`, `bpy.utils`, `bpy.path`, `bpy.data.{libraries,texts,movieclips,sounds,cache_files,volumes,fonts}`; keine Dunder, `ClassDef`, `Lambda`, `With`, `Async*`, `Global`/`Nonlocal`.
- **Schicht 2 – Restricted Builtins zur Laufzeit (`make_guest_builtins` in `BLENDER_ENTRY`):**
  - Gast-`exec` erhält kein `open`, `eval`, `exec`, `compile`, `getattr`, `setattr`, `delattr`, `globals`, `locals`, `vars`, `dir`, `input`, `breakpoint`, `memoryview`, `type`; `__import__` lässt nur die fünf erlaubten Root-Module (`level=0`) zu. Unser Entry läuft außerhalb des Gast-Dicts mit vollen Rechten.
- **Schicht 3 – Nach-`exec`-Enforcement & Job-Isolation:**
  - `enforce_settings()` skaliert `resolution_x/y` auf `max_pixels`, setzt `resolution_percentage=100`, `frame_start=frame_end=1`, Sample-Cap, PNG-Ziel `renders/frame_` und deaktiviert `.blend`-Save für Gäste; Prozessgruppen-Timeout beendet hängende Szenen; kein Asset-ZIP für Gäste; Outputs landen **nie** automatisch im Public-Bucket. Ohne `AGENT_GUEST_CAN_EXECUTE=1` gilt zudem `can_persist_private(actor) == False`: `blender_render_job_stream` schreibt dann **0 Bytes in private oder öffentliche Buckets** – Frames, ZIP und 3D-Modelle bleiben im flüchtigen `job_dir` und gehen direkt an Browser-Gallery/`Model3D`/Download (`meta.ephemeral=True`, Trace `guest_ephemeral_only`). Auch `store.log_job()` hält solche Gast-Jobs nur in einem prozesslokalen Ring (≤20 Einträge unter `AGENT_LOCAL_DIR/jobs_ephemeral_<actor>.json`, ohne `error`-Traceback/`metrics`) statt `logs/jobs_<actor>.json` im privaten Bucket anzulegen. Mit `AGENT_GUEST_CAN_EXECUTE=1` schreibt `check_actor_path(..., write=True)` ausschließlich unter `home/users/<sub_hash>/` bzw. dem eigenen Gast-Home.
- **Blender-Ergebnis vs. Prozess-Exit:** Ein gestoppter Blender-Prozess kann Exit 0 ohne geschriebenen Frame liefern. `meta.status=error` bei 0 Frames; der Browser zeigt `[FEHLER]` statt eines falschen Erfolgs und behält den Hinweis auch bei langen Logs. Ein ZIP mit nur Skript/Teildaten ist kein Bild.
- **Gast-GPU-Quota:** ZeroGPU (`spaces.zero.client`) liest den HF-OAuth-User-Token aus den Request-Headern. Gast-GPU ist deshalb nur mit `actor.is_hf_logged_in` erlaubt → verbraucht die Quota des Gasts, nicht die des Space-Owners.
- **Ehrliche Restgrenze:** Auf HF Spaces laufen Gradio und Subprozesse ohne `bwrap`/User-Namespace unter demselben Container-Kontext mit idmapped FUSE-Mounts; Python/AST-Sandboxing ist kein Kernel-Seccomp-Profil. Für feindselige, unmoderierte Dauer-Multi-Tenancy `AGENT_GUEST_ANON_CPU_DEMO=0` oder `AGENT_GUEST_BLENDER_DEMO=0` setzen (Shell bleibt ohnehin immer Owner-only).

---

## 9. Gehärtetes Protokoll für deinen lokalen Worker (Empfehlung)
Der Space stellt die Mailbox (`mailbox.py`) bereit. Dein lokaler Worker/Approver sollte zusätzlich zu `PUBKEY`-Verify, `worker`-Match, `exp` und `mkstemp`+`os.replace` diese Punkte umsetzen:

1. **Audit-Kette beim Start verifizieren:** Jede Zeile muss `rec["prev"] == sha256(vorherige_rohe_zeile)` erfüllen – sonst sofort stoppen (Tamper-Evidence).
2. **Crash-sicheres Staging & Rollback:** Nicht nur `accepted` vor dem Schreiben markieren. Alle Dateien zuerst nach `staging/<job_id>/` schreiben + `fsync`, alte Zieldateien sichern, atomar verschieben, Verzeichnis-`fsync`; unvollendete Journals beim Start zurückrollen oder abschließen statt halb geschriebene Projekte als „Replay“ zu blockieren.
3. **Symlink-TOCTOU-Schutz:** Pfadsegmente ab `ROOT` mit `os.open(..., O_NOFOLLOW | O_DIRECTORY, dir_fd=fd)` öffnen statt `resolve()` vor `os.replace()`. Hardlinks (`st_nlink > 1`), Gerätedateien/FIFOs ablehnen.
4. **Selbstschutz-Denylist (gilt auch bei gültiger Signatur!):** Worker-Skript/Binary, `AUDIT_LOG`, `.env*`, `.ssh/`, `.aws/`, `.gnupg/`, `.git/hooks/`, Shell-RCs (`~/.bashrc`, `~/.zshrc`) und Key-Dateien nie überschreiben – schützt vor Prompt-Injection-Diffs, die im Stress durchgeklickt werden.
5. **Strikte Kanonicalisierung & Kontextbindung:**
   - `ensure_ascii=True, allow_nan=False`, Pfade Unicode-`NFC`, `\x00`, `\`, Laufwerksbuchstaben und ADS (`:`) ablehnen.
   - Signierte Felder: `v`, `domain` (`agent-workstation/local-worker/v1`), `id`, `proposal_id`/`proposal_sha256`, `worker`, `iat`, `exp` (`0 < exp - iat <= MAX_TTL`, `iat <= now + 30 s`), `ops`.
6. **Gesamtbudgets:** Envelope ≤ 1 MB (erzwingt auch der Space), Gesamtsumme aller `content`-Bytes, max. Pfadtiefe, freier Disk-Platz vor Apply.
7. **Polling-Hygiene:** Bei leerem Poll (`{"status": "empty"}` / `204`) mindestens `0.5–1 s` warten (verhindert 100%-CPU-Busy-Loop, falls Long-Polling nicht greift); bei `401/403` sofort stoppen; HTTPS-Pflicht außer `127.0.0.1`/`localhost`.
8. **Dateirechte erhalten:** `mkstemp` erzeugt `0600` → vorhandenen `stat.S_IMODE` der Zieldatei übernehmen, sonst `0644 & ~umask`.
9. **Signiertes Execution-Receipt:** Worker signiert `{job_id, job_sha256, status, files: {path: sha256_after}, ts}` mit einem **eigenen Worker-Key** → dein lokales Approval-Tool prüft echte Ausführung, ohne dem Space-Status vertrauen zu müssen.
10. **Diff vor Signatur:** Das lokale Approval-Tool zeigt immer den Unified-Diff gegen den echten lokalen Stand + betroffene Pfade, bevor `key.sign()` aufgerufen wird. Privkey verschlüsselt (PKCS#8 / OS-Keyring) ablegen.

---

## 10. OAuth im Browser testen (iFrame-Falle)
- Setze in `README.md` `hf_oauth: true` + `hf_oauth_scopes: [openid, profile]`.
- Teste den Owner-Login **nicht** im eingebetteten Hugging-Face-iFrame (`huggingface.co/spaces/...`), sondern über die direkte Space-URL:
  `https://<owner>-<space>.hf.space`
  (Safari / Chrome Incognito / strikte Third-Party-Cookie-Blocker verhindern sonst die Session-Cookies im iFrame).
- Wir fordern bewusst **keine** Repo-Scopes von Besuchern an und speichern keine `gr.OAuthToken`s.
