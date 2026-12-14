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
short_description: Dynamic agent workstation boilerplate 4ZeroGPU2
sdk_version: 6.33.0
hf_oauth: true
---

---


---

<details><summary>My Problem

</summary>

##### AI gets smarter. I get a problem.

> Heads up: This might seriously confuse you. Read `/docs` first, then come back here. It will make a lot more sense.

I play with agents and tools, then run into the limits of tiny Linux backends in commercial systems. Less than 2 GB RAM, and I want to test a NumPy or pandas script alongside Diffusers? Are they kidding? How long will that build take, and how many tokens will the agent eat while waiting? WTF! 😠

I am a lazy admin. That means I would rather spend a week building a workstation than repeat the same setup, model build and test fifty times. Give an agent the CPU, RAM or GPU that a task actually needs, when that hardware is available. Keep the expensive stuff under human control. I want my bash, my logs and my kill switch. I decide when to stop a job, not a mysterious platform.

### Steps of madness, because I need power

> ⚠️ Raw notes from an unconstrained developer. If it is legal, useful and can be made safe, why not try?

1. Build a small CLI and give it fine-grained, minimal access.
2. Make it work CPU-first, with ZeroGPU or dedicated GPU only when the job needs it. A model that insists on putting everything on CUDA needs a better workflow, not another blind retry.
3. Discover that an agent needs jobs, storage, identity, limits, logs and a way to recover when a Space restarts. A Python function alone is not enough.
4. Remember all the Gradio chains we already built and tested. I hate repeating them, but they taught us how to make the UI useful.
5. Account for different hardware and quotas. Free, paid and enterprise users do not get the same resources, and requested GPU duration is not a billing receipt.
6. Keep the server-side guards. Hiding a button is not authorization, and an agent must not get rights by claiming to be the owner.
7. Give agents a working tool and give humans a UI for login, testing, watching and emergency stop.
8. The current MCP server uses **stdio** and a local client that calls guarded Gradio APIs. Gradio also exposes its own API. SSE, Streamable HTTP and a separate REST service are ideas for later, not transports this repository already ships.
9. Read the docs before asking the agent to act. Then play with it for real.

</details>

---

##### Hate reading? Know what you do? Crazy enought? read [lazy_ones.md](lazy_ones.md) its realy short. i swear!

---

# Agent Workstation - boilerplate (DE / EN )
> TR-UI soon, sorry

Give your agents room to work. Start with the hardware you have and scale when your account, Space and budget allow it. Hate rebuilding models and waiting to test AI ideas? This is an agent-first workstation with MCP over stdio, a guarded Gradio API and a human UI for login, previews, logs and stopping jobs. Read `/docs` first. Really! 😄

Hardware figures such as 2 CPUs with 16 GB RAM or 192 CPUs, 2 TB RAM and an RTX 6000 Pro describe possible configurations, **not** a free-tier entitlement or a promise that a specific Space offers them. Check current availability, price, quota and permissions before running expensive jobs.

---

<details>
  <summary> 🇩🇪 Deutsch

  </summary>

### Worum geht es?

Eine Agenten-Workstation auf Hugging Face Spaces oder lokal, zuerst für CPU-Aufgaben. Agenten arbeiten über den lokalen MCP-stdio-Server und `agent_client.py` mit den geschützten Gradio-Endpunkten. Die Gradio-Oberfläche ist für Menschen da: HF-Login, Tests, Vorschauen, Live-Logs und Not-Aus. Ein eigener MCP-Streamable-HTTP- oder Quart-Dienst ist **noch nicht** Bestandteil dieser App.

Ich baue lieber einmal ordentlich, statt Modelle und Tests immer wieder von Hand aufzusetzen. Welche CPU-, RAM- und GPU-Hardware verfügbar oder kostenlos ist, hängt vom konkreten Space und Tarif ab. GPU-Arbeit braucht eine bewusste Freigabe; die angeforderte Laufzeit ist keine gemessene Abrechnung.

#### 📚 Dokumentation

- [`CHANGELOG.md`](./CHANGELOG.md): Versionen und Zeitstempel
- [`AGENTS.md`](./AGENTS.md): Space-Briefing für Agenten
- [`docs/SECURITY.md`](./docs/SECURITY.md): Vertrauensgrenzen, OAuth-`sub`, Signaturen und lokaler Worker
- [`docs/WEB_AGENT_PROMPT.md`](./docs/WEB_AGENT_PROMPT.md): Startvorlage für Web-Agenten
- [`docs/MCP.md`](./docs/MCP.md): lokaler MCP-Client und Tools
- [`docs/LIMITS.md`](./docs/LIMITS.md): gemessene Limits und Gast-Caps
- [`docs/RULES.md`](./docs/RULES.md): Regeln für Agenten
- [`docs/ROADMAP.md`](./docs/ROADMAP.md): Ist-Stand, offene Fragen und Pläne

Platzhalter in den Anleitungen: `<INPUT_SPACE_ID>`, `<INPUT_HF_TOKEN>`, `<INPUT_OWNER_KEY>`, `<INPUT_APPROVER_PUBKEY>`, `<INPUT_BUCKET_ID>`, `<INPUT_LOCAL_REPO_PATH>`. Niemals echte Secrets in README, Chat, Logs oder URLs kopieren.

### Was die App kann

- **Identität und Rechte:** Die App leitet Rollen bei jedem Aufruf serverseitig neu ab. Auch Listener mit `api_name=False` sind geschützt. Initiale Gradio-Werte sind öffentlich neutral; private Informationen werden erst nach Prüfung geladen. Der Owner wird über eine stabile OAuth-`sub` gepinnt oder per `AGENT_OWNER_SUB` vorgegeben. Ein versteckter UI-Bereich ersetzt keine Autorisierung.
- **Agenten und Browser:** Der Agent kann einen Job starten; der eingeloggte Owner sieht ihn später in der Jobliste, kann Logs anhängen und den registrierten Job stoppen. Die Stop-Aktion wartet nicht hinter einem langen Render in der Gradio-Queue. Niemals eine freie PID als Job-ID behandeln.
- **Blender:** Portabler Blender mit CPU-Render, Live-Log, Bildvorschau und Ergebnis-ZIP mit Szenendatei, Snapshot und `.blend`. Ein ZIP ohne fertigen Frame ist kein erfolgreicher Render. Gäste haben nur die ausdrücklich aktivierte, begrenzte Showcase-Demo mit AST-Prüfung und Caps.
- **Modelle:** Dynamische Inspektion öffentlicher Diffusers-Repos, CPU-Preload und Bild-/Video-Pipelines, unter anderem FLUX, SDXL, Qwen-Image und Wan. Eigene Checkpoints, LoRAs und Filter bleiben Owner-only. `cold`, `warm` und `hot` sind Laufzeitdiagnosen, keine HF-Rechnung.
- **Task-Manager und Prozesse:** CPU/RAM, Heap getrennt vom Page-Cache, PSS und geschützte System-/Mount-Prozesse. Kindprozesse erhalten nur erlaubte Umgebungsvariablen. Timeout und Stop arbeiten mit kontrollierten Prozessgruppen.
- **Speicher:** Privates `/data`, optional öffentliches `/public_files`. Public-Schreiben und Löschen bleiben Owner-Operationen; ohne zweiten Bucket gibt es einen definierten Präfix-Fallback. Dateien, Logs und Ergebnisse können in den Bucket synchronisiert werden.
- **Lokaler Worker:** Vorschläge und signierte Freigaben über eine Mailbox. Der private Ed25519-Schlüssel bleibt lokal; der Space kennt nur den öffentlichen Prüfschlüssel. Der Worker-Token ist ein eigenes Secret.

### Schnellstart

1. Space mit Gradio-SDK und Python 3.12 duplizieren. Hardware, Preis und ZeroGPU-Quota vor GPU-Jobs prüfen.
2. Privaten Bucket mit Schreibzugriff unter `/data` mounten. Optional einen **öffentlichen** Showcase-Bucket unter `/public_files` mounten. Sichtbarkeit und Mount-Rechte bewusst prüfen; nach Mount-Änderungen kann ein Factory-Reboot nötig sein.
3. Secrets in den Space-Einstellungen setzen, nicht im Repo: eng begrenzter `AGENT_HF_TOKEN`, optional `AGENT_APPROVER_PUBKEY` oder `AGENT_OWNER_KEY`. `AGENT_ALLOW_GPU=0` lassen, bis GPU-Nutzung gewollt ist. Optional den stabilen Owner-`sub` über `AGENT_OWNER_SUB` vorgeben.
4. Direkt über die `*.hf.space`-Adresse mit HF anmelden, wenn der Login im eingebetteten Frame wegen Cookie-Regeln scheitert. Owner-Identität und angezeigte Rechte prüfen.
5. [`docs/WEB_AGENT_PROMPT.md`](./docs/WEB_AGENT_PROMPT.md) und [`docs/MCP.md`](./docs/MCP.md) lesen. Erst einen kleinen CPU-Job, dann Vorschau, Log und Stop testen. GPU nur nach konkreter Freigabe.

### Wichtige Einstellungen

| Name | Zweck |
|---|---|
| `AGENT_HF_TOKEN` | Eng begrenzter HF-Zugriff für benötigte Ressourcen; als Secret speichern |
| `AGENT_OWNER_SUB` | Stabile Owner-Identität ohne Username-Raten |
| `AGENT_OWNER_KEY`, `AGENT_APPROVER_PUBKEY` | Optionale Agenten-Authentifizierung; private Signierschlüssel nie auf den Space |
| `SPACE_DEBUG_MODE`, `SHOW_USER_INSTANCE_IN_UI` | Owner-Diagnose und Sichtbarkeit von Instanzdaten |
| `AGENT_ALLOW_GPU`, `AGENT_MAX_GPU_DURATION` | GPU-Sperre und Obergrenze, keine Aussage über tatsächliche HF-Quota |
| `SHOWCASE_MODE`, `AGENT_GUEST_BLENDER_DEMO`, `AGENT_GUEST_ANON_CPU_DEMO` | Öffentliche Demo und Gastgrenzen |
| `AGENT_GUEST_CAN_EXECUTE` | Standard `0`; nicht beiläufig aktivieren |
| `AGENT_WORKER_TOKEN` | Separater Bearer-Token für die Worker-Mailbox |
| `HF_BUCKET_ID`, `AGENT_PUBLIC_BUCKET_ID`, `AGENT_PUBLIC_MOUNT_PATH` | Private und öffentliche Speicherziele |
| `AGENT_PUBLIC_MAX_FILE_MB`, `AGENT_MIN_FREE_GB`, `AGENT_MAX_CACHED_MODELS`, `AGENT_LOG_MODE` | Upload-, Platz-, Cache- und Log-Grenzen |

### Agenten-Zugriff und Sicherheit

Die benannten Gradio-APIs decken Status, eigene Jobs, Prozesse, Modell-Inspektion, Blender, Bild/Video, CPU/GPU-Runner, Dateien, Einstellungen, Showcase und Worker-Mailbox ab. Sie sind kein eigener REST-Server. MCP arbeitet in dieser Version lokal über stdio und den Gradio-Client. Einzelne Aktionen haben unterschiedliche Rechte und Kosten: öffentlich lesbare Statusdaten sind rollengefiltert; Publizieren, Backups, Shell und GPU sind nicht für beliebige Besucher freigegeben. Für konkrete Tool-Parameter und Grenzen gelten [`docs/MCP.md`](./docs/MCP.md) und [`docs/SECURITY.md`](./docs/SECURITY.md). Kein grüner Test ersetzt eine Prüfung deiner Space-Konfiguration.

</details>

---

<details>
  <summary> 🇬🇧 English

  </summary>

### What is this?

An agent workstation for Hugging Face Spaces or local use, built for CPU-first workflows. Agents currently use a **local MCP stdio server**, `agent_client.py` and the guarded Gradio endpoints. Gradio is the human interface for HF login, testing, previews, live logs and emergency stop. A standalone MCP Streamable HTTP, SSE or Quart service is **not shipped here**.

The lazy-admin idea is simple: build a reusable workstation once instead of repeating model setups and tests. Available or free CPU, RAM and GPU resources depend on the actual Space and account. Requested GPU duration is not a billing receipt.

#### Documentation

- [`CHANGELOG.md`](./CHANGELOG.md): versions and timestamps
- [`AGENTS.md`](./AGENTS.md): live agent briefing
- [`docs/SECURITY.md`](./docs/SECURITY.md): trust boundaries, OAuth `sub`, signing and local worker
- [`docs/WEB_AGENT_PROMPT.md`](./docs/WEB_AGENT_PROMPT.md): web-agent setup prompt
- [`docs/MCP.md`](./docs/MCP.md): local MCP client and tools
- [`docs/LIMITS.md`](./docs/LIMITS.md): measured limits and guest caps
- [`docs/RULES.md`](./docs/RULES.md): rules for agents
- [`docs/ROADMAP.md`](./docs/ROADMAP.md): current state, open questions and plans

Documentation placeholders: `<INPUT_SPACE_ID>`, `<INPUT_HF_TOKEN>`, `<INPUT_OWNER_KEY>`, `<INPUT_APPROVER_PUBKEY>`, `<INPUT_BUCKET_ID>`, `<INPUT_LOCAL_REPO_PATH>`. Never paste real secrets into the README, chat, logs or URLs.

### Features

- **Identity and permissions:** Every listener, including `api_name=False`, derives permissions again on the server. Initial Gradio component values are public-safe. Private data is loaded only after verification. Owner identity is pinned to a stable OAuth `sub` or configured using `AGENT_OWNER_SUB`. A hidden UI control is not an authorization boundary.
- **Agent to browser:** An agent can start a job; the owner can log in later, find it, attach its live log and stop the registered job. Emergency stop is not stuck behind a long render in the Gradio queue. Arbitrary PIDs are not job IDs.
- **Blender:** Portable Blender, CPU rendering, live logs, image preview and an output ZIP with the user scene, snapshot and `.blend` file. A ZIP with no finished frame does not mean success. Guests get only an explicitly enabled, capped showcase demo with AST checks.
- **Models:** Dynamic inspection of public Diffusers repositories, CPU preloading and image/video pipelines including FLUX, SDXL, Qwen-Image and Wan. Custom checkpoints, LoRAs and filters are owner-only. `cold`, `warm` and `hot` describe runtime phases, not HF billing.
- **Task manager and processes:** CPU/RAM readings, heap separate from reclaimable page cache, PSS and protected system/mount processes. Child processes receive an allowlist of environment variables; timeouts and stops target controlled process groups.
- **Storage:** Private `/data` and optional public `/public_files`. Public writes and cleanup are owner operations; a defined prefix fallback exists without a second bucket. Outputs, logs and working files can be synced to the bucket.
- **Local worker:** A proposal mailbox and signed approvals. The Ed25519 private key stays local, while the Space holds only the public verification key. The worker token is a separate secret.

### Quick start

1. Duplicate the Space using the Gradio SDK and Python 3.12. Check hardware availability, pricing and ZeroGPU quota before GPU work.
2. Mount a writable private bucket at `/data`. Optionally mount a **public** showcase bucket at `/public_files`. Review visibility and permissions. Mount changes may require a factory reboot.
3. Set secrets in Space settings, never in the repository: a narrowly scoped `AGENT_HF_TOKEN`, optionally `AGENT_APPROVER_PUBKEY` or `AGENT_OWNER_KEY`. Keep `AGENT_ALLOW_GPU=0` until GPU use is intentional. Optionally set the stable owner `sub` using `AGENT_OWNER_SUB`.
4. Sign in through the direct `*.hf.space` URL if embedded login fails because of browser cookie rules. Confirm the displayed owner identity and permissions.
5. Read [`docs/WEB_AGENT_PROMPT.md`](./docs/WEB_AGENT_PROMPT.md) and [`docs/MCP.md`](./docs/MCP.md). Start with a small CPU job; inspect its preview and log, then try stop. Approve GPU work per call.

### Key settings

| Name | Purpose |
|---|---|
| `AGENT_HF_TOKEN` | Narrowly scoped HF access to required resources; store as a secret |
| `AGENT_OWNER_SUB` | Stable owner identity instead of guessing from a username |
| `AGENT_OWNER_KEY`, `AGENT_APPROVER_PUBKEY` | Optional agent authentication; signing private keys stay off the Space |
| `SPACE_DEBUG_MODE`, `SHOW_USER_INSTANCE_IN_UI` | Owner diagnostics and instance-data visibility |
| `AGENT_ALLOW_GPU`, `AGENT_MAX_GPU_DURATION` | GPU gate and duration cap, not actual HF quota consumption |
| `SHOWCASE_MODE`, `AGENT_GUEST_BLENDER_DEMO`, `AGENT_GUEST_ANON_CPU_DEMO` | Public demo and guest limits |
| `AGENT_GUEST_CAN_EXECUTE` | Defaults to `0`; do not enable casually |
| `AGENT_WORKER_TOKEN` | Separate bearer token for the worker mailbox |
| `HF_BUCKET_ID`, `AGENT_PUBLIC_BUCKET_ID`, `AGENT_PUBLIC_MOUNT_PATH` | Private and public storage targets |
| `AGENT_PUBLIC_MAX_FILE_MB`, `AGENT_MIN_FREE_GB`, `AGENT_MAX_CACHED_MODELS`, `AGENT_LOG_MODE` | Upload, free-space, cache and logging limits |

### Agent access and safety

The named Gradio APIs cover health, own jobs, processes, model inspection, Blender, image/video, CPU/GPU runners, files, settings, showcase and the worker mailbox. They are not a standalone REST server. MCP currently runs locally over stdio and the Gradio client. Each operation has its own rights and costs: public status is role-filtered; publishing, backup, shell and GPU work are not available to arbitrary visitors. For exact tools and limits, read [`docs/MCP.md`](./docs/MCP.md) and [`docs/SECURITY.md`](./docs/SECURITY.md). A passing test does not certify your Space configuration.

</details>

---

<details>
  <summary> 🇹🇷 Türkçe

  </summary>

### Bu proje nedir?

Hugging Face Spaces üzerinde veya yerel olarak kullanılabilen, önce CPU işlerine odaklanan bir ajan çalışma istasyonudur. Ajanlar şu anda **yerel MCP stdio sunucusu**, `agent_client.py` ve korumalı Gradio uç noktaları üzerinden çalışır. Gradio ise insanların HF ile giriş yapması, test etmesi, önizleme ve canlı günlükleri görmesi ve acil durumda işi durdurması içindir. Bağımsız bir MCP Streamable HTTP, SSE veya Quart servisi **bu sürümde yoktur**.

Tembel sistem yöneticisi fikri şu: aynı model kurulumunu ve testi tekrar tekrar yapmak yerine bir kez işe yarayan bir istasyon kur. Hangi CPU, RAM veya GPU kaynaklarının mevcut ya da ücretsiz olduğu kullanılan Space'e ve hesaba bağlıdır. İstenen GPU süresi gerçek fatura veya kota tüketimi değildir.

#### Belgeler

- [`CHANGELOG.md`](./CHANGELOG.md): sürümler ve zaman damgaları
- [`AGENTS.md`](./AGENTS.md): ajanlar için çalışma bilgileri
- [`docs/SECURITY.md`](./docs/SECURITY.md): güven sınırları, OAuth `sub`, imzalama ve yerel işçi
- [`docs/WEB_AGENT_PROMPT.md`](./docs/WEB_AGENT_PROMPT.md): web ajanı başlangıç yönergesi
- [`docs/MCP.md`](./docs/MCP.md): yerel MCP istemcisi ve araçlar
- [`docs/LIMITS.md`](./docs/LIMITS.md): ölçülen sınırlar ve misafir kotaları
- [`docs/RULES.md`](./docs/RULES.md): ajan kuralları
- [`docs/ROADMAP.md`](./docs/ROADMAP.md): mevcut durum, açık sorular ve planlar

Belgelerdeki yer tutucular: `<INPUT_SPACE_ID>`, `<INPUT_HF_TOKEN>`, `<INPUT_OWNER_KEY>`, `<INPUT_APPROVER_PUBKEY>`, `<INPUT_BUCKET_ID>`, `<INPUT_LOCAL_REPO_PATH>`. Gerçek gizli bilgileri README'ye, sohbete, günlüklere veya URL'lere koymayın.

### Özellikler

- **Kimlik ve yetki:** `api_name=False` olanlar dahil tüm dinleyiciler her çağrıda yetkiyi sunucu tarafında yeniden belirler. İlk Gradio bileşenleri herkese açık güvenli değerlerle açılır; özel bilgiler ancak doğrulamadan sonra yüklenir. Sahip kimliği kararlı OAuth `sub` değerine sabitlenir veya `AGENT_OWNER_SUB` ile tanımlanır. Gizli bir düğme tek başına yetkilendirme değildir.
- **Ajan ve tarayıcı:** Ajan işi başlatabilir; sahip daha sonra giriş yapıp işi bulabilir, canlı günlüğü izleyebilir ve kayıtlı işi durdurabilir. Acil durdurma uzun bir Gradio render kuyruğunun arkasında beklemez. Rastgele PID değerleri iş kimliği değildir.
- **Blender:** Taşınabilir Blender ile CPU render, canlı günlük, görsel önizleme ve kullanıcı sahnesi, anlık görüntü ile `.blend` dosyasını içeren sonuç ZIP'i. Tamamlanmış kare olmadan üretilen ZIP başarı sayılmaz. Misafirler ancak açıkça etkinleştirilmiş, AST denetimli ve sıkı sınırları olan vitrini kullanabilir.
- **Modeller:** FLUX, SDXL, Qwen-Image ve Wan dahil herkese açık Diffusers depolarını dinamik inceleme, CPU'da ön yükleme ve görsel/video işlem hatları. Özel checkpoint, LoRA ve filtreler yalnızca sahibe açıktır. `cold`, `warm` ve `hot` çalışma aşamalarını anlatır; HF faturası değildir.
- **Görev yöneticisi ve süreçler:** CPU/RAM ölçümleri, geri kazanılabilir sayfa önbelleğinden ayrı heap, PSS ve korunan sistem/mount süreçleri. Alt süreçler yalnızca izin listesindeki ortam değişkenlerini alır; zaman aşımı ve durdurma kontrollü süreç gruplarına uygulanır.
- **Depolama:** Özel `/data` ve isteğe bağlı herkese açık `/public_files`. Herkese açık alana yazma ve temizleme yalnızca sahip işlemidir; ikinci bucket yoksa tanımlı bir önek yedeği vardır. Sonuçlar, günlükler ve çalışma dosyaları bucket'a eşitlenebilir.
- **Yerel işçi:** Teklif posta kutusu ve imzalı onaylar. Ed25519 özel anahtarı yerelde kalır; Space yalnızca açık doğrulama anahtarını tutar. İşçi token'ı ayrı bir gizli bilgidir.

### Hızlı başlangıç

1. Space'i Gradio SDK ve Python 3.12 ile çoğaltın. GPU işi başlatmadan önce donanımın kullanılabilirliğini, fiyatı ve ZeroGPU kotasını kontrol edin.
2. Yazılabilir özel bucket'ı `/data` konumuna bağlayın. İsteğe bağlı **herkese açık** vitrin bucket'ını `/public_files` konumuna bağlayın. Görünürlük ve izinleri denetleyin; mount değişikliği factory reboot gerektirebilir.
3. Gizli bilgileri depoya değil Space ayarlarına ekleyin: dar kapsamlı `AGENT_HF_TOKEN`, isteğe bağlı `AGENT_APPROVER_PUBKEY` veya `AGENT_OWNER_KEY`. GPU kullanımı bilinçli olarak açılana dek `AGENT_ALLOW_GPU=0` tutun. İsterseniz kararlı sahip `sub` değerini `AGENT_OWNER_SUB` ile ayarlayın.
4. Gömülü giriş çerez kuralları yüzünden çalışmıyorsa doğrudan `*.hf.space` adresinden HF ile giriş yapın. Görünen sahip kimliğini ve yetkileri kontrol edin.
5. [`docs/WEB_AGENT_PROMPT.md`](./docs/WEB_AGENT_PROMPT.md) ve [`docs/MCP.md`](./docs/MCP.md) belgelerini okuyun. Küçük bir CPU işiyle başlayın; önizleme ve günlüğe bakın, ardından durdurmayı deneyin. GPU işlemlerine her çağrı için ayrı onay verin.

### Önemli ayarlar

| Ad | Amaç |
|---|---|
| `AGENT_HF_TOKEN` | Gerekli kaynaklarla sınırlı HF erişimi; gizli bilgi olarak saklayın |
| `AGENT_OWNER_SUB` | Kullanıcı adına güvenmek yerine kararlı sahip kimliği |
| `AGENT_OWNER_KEY`, `AGENT_APPROVER_PUBKEY` | İsteğe bağlı ajan kimlik doğrulaması; özel imza anahtarları Space dışında kalır |
| `SPACE_DEBUG_MODE`, `SHOW_USER_INSTANCE_IN_UI` | Sahip tanılama bilgisi ve örnek verilerinin görünürlüğü |
| `AGENT_ALLOW_GPU`, `AGENT_MAX_GPU_DURATION` | GPU kapısı ve süre sınırı; gerçek HF kota tüketimi değil |
| `SHOWCASE_MODE`, `AGENT_GUEST_BLENDER_DEMO`, `AGENT_GUEST_ANON_CPU_DEMO` | Herkese açık vitrin ve misafir sınırları |
| `AGENT_GUEST_CAN_EXECUTE` | Varsayılan `0`; düşünmeden açmayın |
| `AGENT_WORKER_TOKEN` | İşçi posta kutusu için ayrı bearer token |
| `HF_BUCKET_ID`, `AGENT_PUBLIC_BUCKET_ID`, `AGENT_PUBLIC_MOUNT_PATH` | Özel ve herkese açık depolama hedefleri |
| `AGENT_PUBLIC_MAX_FILE_MB`, `AGENT_MIN_FREE_GB`, `AGENT_MAX_CACHED_MODELS`, `AGENT_LOG_MODE` | Yükleme, boş alan, önbellek ve günlük sınırları |

### Ajan erişimi ve güvenlik

Adlandırılmış Gradio API'leri durum, kendi işleri, süreçler, model inceleme, Blender, görsel/video, CPU/GPU çalıştırıcıları, dosyalar, ayarlar, vitrin ve işçi posta kutusunu kapsar. Bunlar bağımsız bir REST sunucusu değildir. MCP şu anda yerelde stdio ve Gradio istemcisi üzerinden çalışır. Her işlemin ayrı yetkisi ve maliyeti vardır: herkese açık durum bilgileri role göre filtrelenir; yayımlama, yedekleme, kabuk ve GPU işleri rastgele ziyaretçilere açık değildir. Kesin araç parametreleri ve sınırlar için [`docs/MCP.md`](./docs/MCP.md) ile [`docs/SECURITY.md`](./docs/SECURITY.md) belgelerine bakın. Başarılı bir test, Space yapılandırmanızın güvenli olduğunu tek başına kanıtlamaz.

</details>

---


### Credits
@VolkanSah

---


#### For the crazy ones

| | | |
|:--|:--:|:--|
| <img src="tim-and-eric-mind-blown.gif" alt="Tim and Eric mind blown" width="260"> | &nbsp;&nbsp; | **Still testing with an [Arena.ai](https://arena.ai) agent. I give it 192 CPUs, 2 TB RAM and 2 RTX 6000s. Better than its own 2 CPUs, 1.9 GB RAM and a 128 MB bucket.** 😄<br><br>The agent survived. The Gradio chains are under observation. |

