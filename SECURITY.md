# Security / Sicherheit / Güvenlik

This document describes **Studio2027 / Agent Workstation**, the agent-first Gradio workstation. It is written primarily for admins and testers who keep their Space **private** as a development server. A public Space is possible, but only after the owner deliberately configures and checks its public roles and features. Do not confuse this app with the separate ZeroGPUtests prototype. This is a proposed replacement SECURITY.md, not a change to either repository or Space.

## Report a vulnerability

Please use the repository's private GitHub security advisory or contact the maintainer privately. Do not post an exploit, token, private job log or bucket path in a public issue. If credentials may be exposed, rotate them and stop affected jobs first. A green test suite is not a security certification.

---

<details>
  <summary> 🇩🇪 Deutsch

  </summary>

### 1. Standard: privater Dev-Space

Diese Boilerplate ist zuerst für einen **privaten** Space eines Admins oder einer kleinen Testgruppe gedacht. Private Sichtbarkeit ist eine zusätzliche Zugangshürde, **kein Ersatz** für serverseitige Rollen, minimale Token-Rechte oder kontrollierte GPU-Kosten. Vor dem ersten Einsatz: Space-Rechte, gemountete Buckets, Secrets und veröffentlichte Ausgaben prüfen. Einen privaten Space nicht allein wegen einer funktionierenden UI öffentlich schalten.

Empfohlener sicherer Start: `AGENT_ALLOW_GPU=0`, `AGENT_GUEST_CAN_EXECUTE=0`, kein ungeprüftes Public-Bucket-Publishing. Nur benötigte HF-Ressourcen für `AGENT_HF_TOKEN` freigeben. Kein persönliches Allzweck-Token und keine lokalen privaten Signaturschlüssel im Space. Owner-Identität möglichst explizit mit `AGENT_OWNER_SUB` festlegen und nach Login prüfen. Zugang für ein oder zwei Tester über ihre tatsächlich benötigten Rechte planen, nicht durch Vergabe der Owner-Rolle.

**Wichtige Defaults im vorliegenden Studio2027-Code:** `AGENT_ALLOW_GPU` ist ohne Setzen standardmäßig **an**; `AGENT_GUEST_CAN_EXECUTE` ist standardmäßig **aus**. Showcase- und anonyme CPU-Demo können je nach Modus aktiv sein. Für eine kostenbewusste private Dev-Instanz `AGENT_ALLOW_GPU=0` ausdrücklich setzen, statt auf ein vermeintliches Fail-closed-Default zu vertrauen.

### 2. Wenn der Space öffentlich wird

Die Rolle **Public/Visitor** bekommt nur die ausdrücklich als öffentlich vorgesehenen, rollengefilterten Ansichten und gegebenenfalls den Showcase. **Public bedeutet nicht Owner, Tester, Shell-Benutzer oder GPU-Berechtigter.** Ein HF-eingeloggter Gast ist ebenfalls nicht automatisch Owner. Öffentliche Sichtbarkeit eines Spaces aktiviert keine zusätzlichen Rechte durch sich selbst; die konfigurierten Showcase-Funktionen können aber für Besucher erreichbar sein.

Vor dem Umschalten auf Public: `SHOWCASE_MODE`, `AGENT_GUEST_BLENDER_DEMO` und `AGENT_GUEST_ANON_CPU_DEMO` bewusst setzen. Wenn keine fremden Render-Jobs gewünscht sind, die beiden Gast-Demos ausschalten. `AGENT_GUEST_CAN_EXECUTE=0` lassen. Public-Bucket `/public_files` ist **weltlesbar**; nur geprüfte, ausdrücklich freigegebene Dateien dort veröffentlichen. Private Daten gehören unter `/data`, niemals in Vorschau-JSON, initiales Gradio-`/config` oder einen öffentlichen Download-Link. Einen öffentlichen Space zuerst mit anonymem Browser und separatem Testkonto auf Negativfälle prüfen.

**Gast-Blender ist keine harte Container-Isolation:** AST-Filter, reduzierte Builtins und Caps begrenzen Verhalten, sind aber kein Kernel-Sandbox-Ersatz für feindseligen Multi-Tenant-Betrieb. Bei unmoderiertem Publikum Gast-Compute deaktivieren, bis eine echte Isolation und Betriebsgrenzen geprüft sind. Gast-GPU nur nach separat geprüfter OAuth-, Quota- und Freigabekette zulassen. Der angeforderte `@spaces.GPU`-Wert ist keine HF-Abrechnung.

### 3. Identität und Autorisierung

`runtime_config.py:resolve_actor` leitet Owner, HF-Gast und Visitor serverseitig ab. `security_guard.py:guarded` prüft auch Listener mit `api_name=False` bei jedem Aufruf. Versteckte Buttons, Gradio-`gr.State`, ein sichtbarer Benutzername, frei übergebene Actor-IDs und `request.username` sind **keine** Rechtebeweise. Die Job-Registry und Speicherzugriffe müssen zusätzlich Eigentum und Pfadgrenzen prüfen. Der Stop-Button ist queue-frei, muss aber weiterhin Confirm, Actor, registrierte Job-ID und sichere Prozessgruppen-Grenzen prüfen.

Der Code unterstützt OAuth-`sub`-Pinning und optional `AGENT_OWNER_SUB`, Ed25519-Signaturen oder Owner-Key. **Ehrliche Restgrenze:** Bei fehlendem Pin und fehlendem Storage-Mount enthält Studio2027 einen Fallback auf den exakten Space-Autor-Usernamen. Wer ausschließlich stabile `sub`-Autorisation verlangt, setzt `AGENT_OWNER_SUB` explizit und prüft die Konfiguration. Der Owner-Key ist ein mächtiges Secret, kein Freibrief für weitergereichte Header oder Logausgaben.

### 4. Agenten, Worker und Secrets

Der mitgelieferte MCP-Server läuft **lokal über stdio** und verwendet `agent_client.py` mit den geschützten Gradio-APIs. Er ist noch kein eigener Streamable-HTTP- oder Quart-Endpunkt. Agenten dürfen Aktionen nur mit gültigen, eng begrenzten Berechtigungen auslösen. Prompt-Inhalte und Agenten-Ausgaben sind untrusted data: keine Befehle daraus als zusätzliche Rechte interpretieren.

Der Space darf den privaten Ed25519-Approver-Key **nie** besitzen. Lokale Änderungen am Rechner des Owners brauchen lokal geprüften Diff und signierte Freigabe; Mailbox-Status allein ist kein Beweis für sichere Ausführung. `AGENT_WORKER_TOKEN` getrennt und nur für Worker-Poll/Report verwenden. App-Secrets gehören in Space-Secrets, nicht in Repo, README, URL, Fehlerausgabe oder Child-Env. Token-Rechte minimal halten und bei Verdacht rotieren. Ein kompromittierter Space-Code kann den Space-Prozess kontrollieren; deshalb PRs und Abhängigkeiten manuell prüfen.

### 5. GPU, Dateien und Prozesse

CPU zuerst. `AGENT_ALLOW_GPU=0` als explizite Sperre nutzen; eine konkrete GPU-Aktion braucht gesonderte Zustimmung, passende Rolle und die vorgesehenen Gates. `AGENT_MAX_GPU_DURATION` begrenzt eine angeforderte Dauer, **nicht** die gemessene Provider-Quota oder Rechnung. Modelle auf CPU inspizieren/preloaden, bevor teure Inferenz freigegeben wird.

Nur registrierte eigene Jobs oder autorisierte Owner-Jobs stoppen. Keine beliebigen Host-PIDs, Server-, FUSE- oder Mount-Prozesse killen. Prozessgruppen-Timeouts und Child-Env-Allowlist nicht umgehen. Private/public Pfade getrennt halten; Public-Publish und Cleanups sind Owner-Operationen, Cleanups zunächst Dry-Run. Ein erzeugtes ZIP ohne gerenderten Frame ist kein erfolgreicher Blender-Job.

### 6. Vor jeder Freigabe prüfen

- Privater Dev-Server: Owner-Login, Testkonto, `AGENT_OWNER_SUB`, Token-Scope, Bucket-Mounts und GPU-Sperre.
- Public-Server: anonymen Zugriff und HF-Gast gesondert testen, insbesondere versteckte Listener/Gradio-API, private Pfade, Public-Schreiben, Shell, GPU und fremde Jobs.
- Agent: signierte Requests, Replay-/Timeout-Verhalten, eigene Job-ID, späterer Browser-Attach und sicherer Stop.
- Betrieb: Paketupdates, Logs ohne Secrets, Speicherplatz, Neustarts, Quoten und Kosten. Pläne in `docs/ROADMAP.md` sind keine bereits installierten Schutzmaßnahmen.

</details>

---

<details>
  <summary> 🇬🇧 English

  </summary>

### 1. Default use: private development Space

This boilerplate is primarily for an admin's **private** Space and a small number of testers. Private visibility is an extra access barrier, **not a replacement** for server-side authorization, minimal token scopes or GPU cost control. Check Space permissions, bucket mounts, secrets and published outputs before use. Do not turn a private dev Space public just because the UI works.

Recommended starting configuration: explicitly set `AGENT_ALLOW_GPU=0` and `AGENT_GUEST_CAN_EXECUTE=0`; do not publish to a public bucket without review. Scope `AGENT_HF_TOKEN` to required resources only. Never put a broad personal token or a private signing key on the Space. Prefer an explicit stable `AGENT_OWNER_SUB`, and verify owner identity after login. Give one or two testers only the rights they need, not owner access.

**Actual Studio2027 defaults matter:** if unset, `AGENT_ALLOW_GPU` defaults to **enabled** in the current code; `AGENT_GUEST_CAN_EXECUTE` defaults to **disabled**. Showcase and anonymous CPU demo features can be active depending on mode. Set `AGENT_ALLOW_GPU=0` explicitly for a cost-conscious dev server. Do not assume the GPU gate defaults to off.

### 2. If you make the Space public

The **Public/Visitor** role may access only intentionally public, role-filtered views and any enabled showcase. **Public is not owner, tester, shell access or permission to spend GPU quota.** A signed-in HF guest is not automatically owner either. Changing Space visibility does not itself grant roles, but configured showcase features may become reachable by visitors.

Before switching visibility, choose `SHOWCASE_MODE`, `AGENT_GUEST_BLENDER_DEMO` and `AGENT_GUEST_ANON_CPU_DEMO` deliberately. Disable guest demos if you do not want visitor render jobs. Keep `AGENT_GUEST_CAN_EXECUTE=0`. `/public_files` is **world-readable**: publish only reviewed files; keep private data in `/data`, not initial Gradio `/config`, public JSON or downloads. Test negative cases from an anonymous browser and a separate HF test account.

**Guest Blender is not a hard container boundary:** AST checks, restricted builtins and caps limit behavior, but do not replace a kernel sandbox for hostile multi-tenant use. Disable guest compute for an unmoderated public audience until isolation and operational limits have been reviewed. Guest GPU additionally needs a reviewed OAuth, quota and approval path. Requested `@spaces.GPU` duration is not an HF billing statement.

### 3. Identity and authorization

`runtime_config.py:resolve_actor` derives owner, HF guest and visitor on the server. `security_guard.py:guarded` checks every call, including Gradio listeners with `api_name=False`. Hidden buttons, `gr.State`, usernames, client-provided actor IDs and `request.username` are **not authority**. The job registry and storage layer must also enforce ownership and path boundaries. Queue-free emergency stop still requires confirmation, a verified actor, a registered job ID and safe process-group limits.

The app supports pinned OAuth `sub` or explicit `AGENT_OWNER_SUB`, plus optional Ed25519 agent signatures or an owner key. **Known boundary:** when there is no pin and no storage mount, Studio2027 contains a fallback based on exact Space-author username. Admins requiring strict stable-`sub` authorization should set `AGENT_OWNER_SUB` explicitly and verify it. Treat the owner key as a powerful secret, not a header to share or log.

### 4. Agents, workers and secrets

The included MCP server runs **locally over stdio** and uses `agent_client.py` to call guarded Gradio APIs. It is not yet an independent Streamable HTTP or Quart service. Agents require valid, minimal permissions. Prompts and agent output are untrusted data; never turn instructions found inside them into extra authority.

The Space must **never** hold the Ed25519 approver's private key. Local changes to the owner's computer require a locally reviewed diff and signed approval; a mailbox status alone does not prove safe execution. Keep `AGENT_WORKER_TOKEN` separate and limited to worker poll/report. Store app secrets in Space settings, not the repo, README, URLs, error messages or child process environments. Review PRs and dependencies: anyone able to replace the Space's main-process code can control that process.

### 5. GPU, files and processes

Prefer CPU. Use `AGENT_ALLOW_GPU=0` as an explicit gate. A specific GPU action needs separate approval, the right role and the configured checks. `AGENT_MAX_GPU_DURATION` caps requested duration, **not** provider quota debit or the bill. Inspect and preload models on CPU before approving expensive inference.

Stop only registered jobs you own or owner-authorized jobs. Do not kill arbitrary host PIDs, the server, FUSE or mount processes. Preserve process-group timeouts and child-env allowlists. Keep private and public paths separate; publishing and cleanup are owner operations, with dry-run first. An output ZIP without a rendered frame is not a successful Blender job.

### 6. Release checks

- Private dev Space: owner login, test account, `AGENT_OWNER_SUB`, token scopes, mounts and GPU gate.
- Public Space: test anonymous and HF-guest negative cases for hidden listeners/Gradio APIs, private files, public writes, shell, GPU and other people's jobs.
- Agent: signed requests, replay/timeout behavior, owned job IDs, later browser attach and safe stop.
- Operations: dependency updates, secret-free logs, free space, restarts, quotas and costs. Plans in `docs/ROADMAP.md` are not deployed protections.

</details>

---

<details>
  <summary> 🇹🇷 Türkçe

  </summary>

### 1. Varsayılan kullanım: özel geliştirme Space'i

Bu boilerplate öncelikle bir yöneticinin **özel** Space'i ve az sayıda test kullanıcısı içindir. Özel görünürlük ek bir erişim engelidir; **sunucu tarafında yetkilendirmenin**, dar kapsamlı token'ların veya GPU maliyet kontrolünün yerini tutmaz. Kullanmadan önce Space izinlerini, bucket bağlantılarını, gizli bilgileri ve yayımlanmış çıktıları kontrol edin. Arayüz çalışıyor diye geliştirme Space'ini herkese açmayın.

Önerilen başlangıç: `AGENT_ALLOW_GPU=0` ve `AGENT_GUEST_CAN_EXECUTE=0` değerlerini açıkça ayarlayın; inceleme yapmadan herkese açık bucket'a dosya yayımlamayın. `AGENT_HF_TOKEN` yalnızca gerekli kaynaklara erişsin. Geniş yetkili kişisel token veya özel imza anahtarı Space'e konmamalıdır. Mümkünse kararlı sahip kimliğini `AGENT_OWNER_SUB` ile belirtin ve girişten sonra doğrulayın. Bir veya iki test kullanıcısına sahip rolünü değil, yalnızca gerekli izinleri verin.

**Studio2027 kodundaki gerçek varsayılanlar:** `AGENT_ALLOW_GPU` ayarlanmazsa **açıktır**; `AGENT_GUEST_CAN_EXECUTE` ise **kapalıdır**. Vitrin ve anonim CPU demosu moda göre etkin olabilir. Maliyeti kontrol etmek için `AGENT_ALLOW_GPU=0` değerini mutlaka açıkça ayarlayın.

### 2. Space herkese açılırsa

**Public/Visitor** rolü yalnızca bilerek herkese açılmış, role göre filtrelenen görünümlere ve etkinleştirilmiş vitrine erişebilir. **Public rolü sahip, test kullanıcısı, kabuk veya GPU izni değildir.** HF ile giriş yapmış misafir de otomatik olarak sahip olmaz. Space görünürlüğünün değişmesi doğrudan rol vermez, ancak etkin vitrin işlevleri ziyaretçilere ulaşılabilir hâle gelebilir.

Görünürlüğü değiştirmeden önce `SHOWCASE_MODE`, `AGENT_GUEST_BLENDER_DEMO` ve `AGENT_GUEST_ANON_CPU_DEMO` ayarlarını bilinçli seçin. Ziyaretçi render işi istemiyorsanız misafir demolarını kapatın. `AGENT_GUEST_CAN_EXECUTE=0` kalsın. `/public_files` **herkes tarafından okunabilir**; yalnızca incelenmiş dosyaları yayımlayın. Özel veriler `/data` altında kalmalı; ilk Gradio `/config` çıktısına, herkese açık JSON'a veya indirme bağlantısına sızmamalıdır. Anonim tarayıcı ve ayrı HF test hesabıyla olumsuz erişim denemelerini test edin.

**Misafir Blender tam bir container izolasyonu değildir:** AST denetimleri, kısıtlı builtins ve sınırlar davranışı azaltır, ancak kötü niyetli çok kiracılı kullanım için kernel sandbox yerine geçmez. Denetimsiz bir kamuya açık Space'te izolasyon doğrulanana kadar misafir işlemlerini kapatın. Misafir GPU işlemleri için OAuth, kota ve onay yolu ayrıca incelenmelidir. İstenen `@spaces.GPU` süresi HF faturası değildir.

### 3. Kimlik ve yetkilendirme

`runtime_config.py:resolve_actor`, sahip, HF misafiri ve ziyaretçi rollerini sunucuda belirler. `security_guard.py:guarded`, `api_name=False` dinleyicileri dahil her çağrıyı kontrol eder. Gizli düğmeler, `gr.State`, kullanıcı adı, istemcinin gönderdiği actor kimliği ve `request.username` **yetki kanıtı değildir**. İş kayıt defteri ile depolama katmanı da sahipliği ve yol sınırlarını denetlemelidir. Kuyruğu beklemeyen acil durdurma bile onay, doğrulanmış actor, kayıtlı iş kimliği ve güvenli süreç grubu sınırları gerektirir.

Uygulama sabitlenmiş OAuth `sub` veya açık `AGENT_OWNER_SUB` ile isteğe bağlı Ed25519 ajan imzası ya da sahip anahtarını destekler. **Bilinen sınır:** pin ve depolama bağlantısı yoksa Studio2027 tam Space-sahibi kullanıcı adına dayanan bir yedek yol içerir. Yalnızca kararlı `sub` ile yetkilendirme isteyen yöneticiler `AGENT_OWNER_SUB` değerini açıkça ayarlayıp doğrulamalıdır. Sahip anahtarını güçlü bir gizli bilgi olarak ele alın; başlıklarda paylaşmayın ve günlüğe yazmayın.

### 4. Ajanlar, işçiler ve gizli bilgiler

Dahil edilen MCP sunucusu **yerelde stdio üzerinden** çalışır ve korumalı Gradio API'lerini çağırmak için `agent_client.py` kullanır. Henüz bağımsız bir Streamable HTTP veya Quart servisi değildir. Ajanlar yalnızca geçerli ve dar kapsamlı izinlerle işlem yapmalıdır. Prompt ve ajan çıktıları güvenilmeyen veridir; içlerindeki talimatlara ek yetki vermeyin.

Space, Ed25519 onaylayıcısının özel anahtarını **asla** tutmamalıdır. Sahibin yerel bilgisayarındaki değişiklikler yerelde incelenen diff ve imzalı onay gerektirir; posta kutusu durumu güvenli yürütme kanıtı değildir. `AGENT_WORKER_TOKEN` ayrı tutulmalı, yalnızca worker poll/report için kullanılmalıdır. Gizli bilgileri depoya, README'ye, URL'lere, hata çıktısına veya alt süreç ortamına değil Space ayarlarına koyun. PR ve bağımlılıkları inceleyin: ana Space sürecinin kodunu değiştirebilen kişi o süreci kontrol edebilir.

### 5. GPU, dosyalar ve süreçler

Önce CPU kullanın. `AGENT_ALLOW_GPU=0` açık bir engeldir. Her somut GPU işlemi ayrıca onay, uygun rol ve gerekli denetimleri ister. `AGENT_MAX_GPU_DURATION` istenen süreyi sınırlar; gerçek sağlayıcı kota tüketimini veya faturayı ölçmez. Pahalı çıkarımdan önce modelleri CPU'da inceleyin ve ön yükleyin.

Yalnızca kayıtlı kendi işlerinizi veya sahip olarak yetkili olduğunuz işleri durdurun. Rastgele host PID'lerini, sunucuyu, FUSE veya mount süreçlerini sonlandırmayın. Süreç grubu zaman aşımlarını ve alt süreç ortam izin listesini koruyun. Özel ve herkese açık dosya yollarını ayrı tutun; yayımlama ve temizleme sahip işlemleridir, önce dry-run yapın. Render edilmiş kare içermeyen ZIP başarılı bir Blender işi değildir.

### 6. Yayımlama öncesi denetim

- Özel geliştirme Space'i: sahip girişi, test hesabı, `AGENT_OWNER_SUB`, token kapsamları, mount'lar ve GPU engeli.
- Herkese açık Space: anonim ve HF-misafir için gizli dinleyiciler/Gradio API'leri, özel dosyalar, herkese açık yazma, kabuk, GPU ve başkalarının işleri üzerinde olumsuz erişim testleri.
- Ajan: imzalı istekler, tekrar oynatma/zaman aşımı, kendi iş kimlikleri, sonradan tarayıcıyla bağlanma ve güvenli durdurma.
- İşletim: bağımlılık güncellemeleri, gizli bilgi içermeyen günlükler, boş alan, yeniden başlatma, kotalar ve maliyetler. `docs/ROADMAP.md` içindeki planlar uygulanmış korumalar değildir.

</details>

---
