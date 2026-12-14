# Contributing to Agent Workstation

This is an agent-first workstation for admins and testers, usually run as a **private development Space**. The human UI is for HF login, previews, testing, watching jobs and emergency stop. The point is not to rebuild the same model environment fifty times. Build a reusable tool once, then let your agent do useful work.

> Start with [`docs/WEB_AGENT_PROMPT.md`](docs/WEB_AGENT_PROMPT.md) and [`docs/MCP.md`](docs/MCP.md). Set up your own Space, give your agent a small CPU task, and play with it for real. If something breaks, tell us what you did and what happened. No need to invent another architecture before trying the tool.

Contributions are welcome. Please keep the difference between **working code**, **tests**, **documentation** and **future plans** visible. This repository's MCP server currently runs locally over **stdio**, using `agent_client.py` and guarded Gradio APIs. A separate Quart, SSE or Streamable HTTP transport is not already implemented just because it appears in an idea or roadmap.

---

<details>
  <summary> 🇩🇪 Deutsch

  </summary>

### Bevor du loslegst

Lies [`README.md`](README.md), [`SECURITY.md`](SECURITY.md), [`docs/WEB_AGENT_PROMPT.md`](docs/WEB_AGENT_PROMPT.md) und die passende Anleitung in `docs/`. Starte mit einer kleinen CPU-Aufgabe auf **deinem eigenen** Space. Schau dir an, was der Agent braucht: Hardware, Jobstatus, Logs, Dateien, Vorschau oder Stop. Für größere Änderungen zuerst ein Issue mit Problem, gewünschtem Verhalten und betroffenen Sicherheitsgrenzen eröffnen. Tippfehler und kleine Doku-Korrekturen können direkt als PR kommen.

Du musst nicht wie der Maintainer schreiben. Klare DE-, EN- oder TR-Beiträge sind willkommen. Wenn du eine bestehende dreisprachige Kernaussage änderst, aktualisiere nach Möglichkeit alle betroffenen Fassungen oder markiere die übrigen ausdrücklich als noch nicht aktualisiert. Keine erfundene Übersetzung als bereits geprüft ausgeben.

### Was bei einer Änderung erhalten bleiben muss

- **Agent zuerst, Mensch behält Kontrolle:** Agenten-Jobs müssen für den berechtigten Owner später in der Browser-UI sichtbar, per Log anhängbar und sicher stoppbar sein. Der Stop-Button darf nicht hinter einer langen Render-Queue festhängen.
- **Berechtigungen pro Aufruf:** `security_guard.py` und die eigentlichen Job-/Speichergrenzen nicht umgehen. Auch `api_name=False` und versteckte Gradio-Listener brauchen Schutz. Client-`gr.State`, freie PIDs, übergebene Rollen und UI-Sichtbarkeit sind keine Autorisierung.
- **Bewährte Ergebnisse behalten:** Ein Blender-PR darf sichtbare Frames, Live-Logs und das ZIP mit User-Szene, Snapshot und `.blend` nicht verlieren. Ein ZIP ohne Frame darf nicht als erfolgreicher Render erscheinen.
- **Kosten ehrlich behandeln:** CPU zuerst. Keine GPU-Jobs oder Preloads ungefragt starten. Dauer-Caps und gemessene App-Laufzeiten sind keine HF-Abrechnung oder garantierte Quota. Für Tests `AGENT_ALLOW_GPU=0` setzen, sofern GPU nicht ausdrücklich Teil des Tests ist.
- **Speicher trennen:** `/data` ist privat; `/public_files` kann weltlesbar sein. Keine Secrets, Owner-Dateien oder privaten Outputs in Public-Buckets, initialem Gradio-`/config`, Logs oder Testartefakten. Public-Schreiben und Cleanup bleiben autorisierte Operationen.
- **Private Entwicklung ist der Standard:** Eine Änderung darf einen privaten Dev-Space nicht stillschweigend veröffentlichen, Gast-Compute einschalten, Bucket-Sichtbarkeit verändern oder `AGENT_GUEST_CAN_EXECUTE` aktivieren.
- **Keine neuen Rechte durch neue Transporte:** Ein weiterer Client, MCP-Tool oder HTTP-Endpunkt muss Authentifizierung, Actor-Zuordnung, Policy, Audit, Limits und Job-Eigentum genauso durchsetzen. Ein Adapter ist kein zweiter, schwächerer Sicherheitskern.

### So reichst du einen PR ein

1. Beschreibe das Problem und das Verhalten für Owner, Tester, Gast und Public/Visitor. Welche Rolle darf was sehen, starten, lesen und stoppen?
2. Halte den Patch klein. Wenn ein großer Umbau nötig ist, trenne reine Extraktion, Verhalten und neue Berechtigungen in nachvollziehbare Schritte. Entferne funktionierende Studio-Funktionen nicht zugunsten eines Dummies.
3. Ergänze passende Offline-/CPU-Tests, besonders Negativfälle: kein Login, fremder Job, fremder Pfad, fehlende Bestätigung und deaktivierte GPU. Wenn ein Test einen echten Space, Bucket oder GPU braucht, kennzeichne ihn und führe ihn nicht automatisch aus.
4. Beschreibe ausgeführte Tests **und nicht ausgeführte Tests**. Ein grüner Syntaxcheck beweist keinen OAuth-/ZeroGPU-Live-Start. Lege keine Token, Keys, Prompt-Rohdaten oder privaten Logs in den PR.
5. Ändere keine Secrets, Mounts, Sichtbarkeit oder laufenden Jobs auf einem Space als Nebenwirkung. PR statt direktem Update des produktiven `main`; der Owner entscheidet über den Merge.
6. Aktualisiere README, `docs/` und Changelog nur für tatsächlich vorhandenes Verhalten. Bewahre das HF-README-Frontmatter. Gib Zeitstempel mit UTC an, falls du einen Changelog-Eintrag erstellst.

### Hilfreiche Beiträge

Ein reproduzierbarer Bugbericht mit Rollen- und Hardware-Kontext, ein kleiner CPU-Test, bessere Warnungen vor teuren Aktionen, sichere Job-Stopps, verständliche DE/EN/TR-Dokumentation oder ein genauer Befund zu einem Modell sind wertvoll. Eine neue Bibliothek oder ein neuer Worker ist nur dann ein Gewinn, wenn seine Rechte, Abhängigkeiten, Abbruchbedingungen und Kosten nachvollziehbar sind. Ungeprüften KI-Code bitte nicht als Sicherheitsfix bezeichnen.

Sicherheitslücken **privat** nach [`SECURITY.md`](SECURITY.md) melden, nicht mit einem öffentlichen Exploit-Issue demonstrieren.

</details>

---

<details>
  <summary> 🇬🇧 English

  </summary>

### Before you start

Read [`README.md`](README.md), [`SECURITY.md`](SECURITY.md), [`docs/WEB_AGENT_PROMPT.md`](docs/WEB_AGENT_PROMPT.md) and the relevant pages in `docs/`. Try a small CPU task on **your own** Space. Notice what your agent actually needs: hardware, job status, logs, files, previews or stop. For a substantial change, open an issue first with the problem, expected behavior and affected trust boundaries. Typos and small documentation fixes can go straight to a PR.

You do not have to sound like the maintainer. Clear contributions in German, English or Turkish are welcome. If you change a core statement that exists in three languages, update all affected versions when possible, or explicitly mark any version that has not yet been updated. Do not present an unreviewed translation as verified.

### Invariants to preserve

- **Agent first, human in control:** Authorized owners must be able to log in later, see an agent-started job, attach its live log and stop it safely. Emergency stop must not wait behind a long render queue.
- **Authorization on every call:** Do not bypass `security_guard.py` or the ownership checks in jobs and storage. Hidden Gradio listeners and `api_name=False` still need guards. Client `gr.State`, arbitrary PIDs, claimed roles and UI visibility do not grant permission.
- **Keep proven output behavior:** Blender changes must preserve visible frames, live logs and the ZIP with user scene, snapshot and `.blend`. A ZIP without a rendered frame must not be reported as success.
- **Be honest about costs:** CPU first. Never start GPU work or preloading as a surprise. A duration cap or measured app time is not an HF invoice or guaranteed quota. Keep `AGENT_ALLOW_GPU=0` for tests unless GPU is expressly required.
- **Separate storage:** `/data` is private; `/public_files` may be world-readable. Do not expose secrets, owner files or private outputs via public buckets, initial Gradio `/config`, logs or test artifacts. Public writes and cleanup stay authorized operations.
- **Private development is the default:** A change must not silently make a dev Space public, turn on guest compute, alter bucket visibility or enable `AGENT_GUEST_CAN_EXECUTE`.
- **No privilege downgrade through another transport:** A new client, MCP tool or HTTP endpoint must enforce authentication, actor mapping, policy, audit, limits and job ownership. An adapter is not a second, weaker security core.

### Pull request workflow

1. Explain the problem and expected behavior for owner, tester, guest and Public/Visitor. Who may see, start, read and stop what?
2. Keep the patch focused. For a large refactor, separate extraction, behavior and new permissions into reviewable steps. Do not replace a working Studio feature with a dummy.
3. Add relevant offline/CPU tests, especially negative cases: no login, someone else's job, private path, missing confirmation and disabled GPU. Mark tests that require a live Space, bucket or GPU; do not run them automatically.
4. State what you tested **and what you did not test**. A syntax pass does not prove a live OAuth or ZeroGPU start. Never include tokens, keys, raw private prompts or logs in a PR.
5. Do not change Space secrets, mounts, visibility or live jobs as a side effect. Use a PR instead of directly updating production `main`; the owner decides when to merge.
6. Update README, `docs/` and changelog only for behavior that exists. Preserve the HF README frontmatter. Use UTC for changelog timestamps.

### Good contributions

A reproducible bug report with role and hardware context, a focused CPU test, clearer warnings before expensive work, safe job stopping, readable DE/EN/TR documentation or a precise model-compatibility finding can all help. A new dependency or worker is useful only if its permissions, failure conditions, cancellation and cost are clear. Do not label unreviewed AI-generated code a security fix.

Report vulnerabilities **privately** as described in [`SECURITY.md`](SECURITY.md), not in a public exploit issue.

</details>

---

<details>
  <summary> 🇹🇷 Türkçe

  </summary>

### Başlamadan önce

[`README.md`](README.md), [`SECURITY.md`](SECURITY.md), [`docs/WEB_AGENT_PROMPT.md`](docs/WEB_AGENT_PROMPT.md) ve `docs/` içindeki ilgili belgeleri okuyun. **Kendi** Space'inizde küçük bir CPU işi deneyin. Ajanın gerçekten neye ihtiyacı olduğunu görün: donanım, iş durumu, günlük, dosya, önizleme veya durdurma. Büyük bir değişiklikten önce sorunu, beklenen davranışı ve etkilenen güven sınırlarını açıklayan bir issue açın. Yazım ve küçük belge düzeltmeleri doğrudan PR olabilir.

Maintainer ile aynı üslupta yazmanız gerekmez. Açık Almanca, İngilizce veya Türkçe katkılar kabul edilir. Üç dilde yer alan temel bir ifadeyi değiştiriyorsanız mümkünse tüm etkilenen sürümleri güncelleyin; güncellenmeyenleri açıkça belirtin. İncelenmemiş bir çeviriyi doğrulanmış gibi sunmayın.

### Korunması gereken kurallar

- **Önce ajan, kontrol insanda:** Yetkili sahip daha sonra giriş yaparak ajanın başlattığı işi görebilmeli, canlı günlüğüne bağlanabilmeli ve güvenle durdurabilmelidir. Acil durdurma uzun render kuyruğunun arkasında beklememelidir.
- **Her çağrıda yetki kontrolü:** `security_guard.py` veya iş ve depolama sahipliği denetimlerini atlamayın. Gizli Gradio dinleyicileri ile `api_name=False` da korunmalıdır. İstemci `gr.State`, rastgele PID, iddia edilen roller ve UI görünürlüğü yetki vermez.
- **Kanıtlanmış çıktıları koruyun:** Blender değişiklikleri görünen kareleri, canlı günlükleri ve kullanıcı sahnesi, anlık görüntü ile `.blend` içeren ZIP'i korumalıdır. Kare içermeyen ZIP başarı diye sunulmamalıdır.
- **Maliyeti doğru anlatın:** Önce CPU. Sürpriz GPU işi veya ön yükleme başlatmayın. Süre sınırı ve ölçülen uygulama süresi HF faturası ya da garanti edilen kota değildir. GPU açıkça gerekli değilse testlerde `AGENT_ALLOW_GPU=0` tutun.
- **Depolamayı ayırın:** `/data` özeldir; `/public_files` herkes tarafından okunabilir olabilir. Gizli bilgiler, sahip dosyaları ve özel çıktılar public bucket, ilk Gradio `/config`, günlük veya test çıktısına sızmamalıdır. Herkese açık alana yazma ve temizleme yetki gerektirir.
- **Varsayılan özel geliştirmedir:** Bir değişiklik geliştirme Space'ini sessizce herkese açmamalı, misafir işlemlerini etkinleştirmemeli, bucket görünürlüğünü değiştirmemeli veya `AGENT_GUEST_CAN_EXECUTE` değerini açmamalıdır.
- **Yeni taşıma yolu daha zayıf olmasın:** Yeni istemci, MCP aracı veya HTTP uç noktası kimlik doğrulama, actor eşleştirme, politika, denetim kaydı, sınırlar ve iş sahipliğini aynı şekilde uygulamalıdır. Adapter ikinci ve daha zayıf bir güvenlik çekirdeği değildir.

### Pull request süreci

1. Sorunu ve sahip, test kullanıcısı, misafir ve Public/Visitor için beklenen davranışı anlatın. Kim neyi görebilir, başlatabilir, okuyabilir ve durdurabilir?
2. Değişikliği odaklı tutun. Büyük bir düzenlemede ayırma, davranış ve yeni yetkileri incelenebilir adımlara bölün. Çalışan Studio özelliğini dummy ile değiştirmeyin.
3. İlgili çevrimdışı/CPU testlerini ekleyin. Giriş yok, başkasının işi, özel yol, onay eksikliği ve kapalı GPU gibi olumsuz durumları sınayın. Canlı Space, bucket veya GPU isteyen testleri işaretleyin; otomatik çalıştırmayın.
4. **Yaptığınız ve yapmadığınız testleri** belirtin. Sözdizimi testi canlı OAuth veya ZeroGPU başlangıcını kanıtlamaz. PR'ye token, anahtar, özel prompt veya günlük koymayın.
5. Yan etki olarak Space gizli bilgilerini, mount'larını, görünürlüğünü veya çalışan işleri değiştirmeyin. Üretim `main` dalını doğrudan güncellemek yerine PR kullanın; birleştirmeye sahip karar verir.
6. README, `docs/` ve changelog'u yalnızca gerçekten mevcut davranışlar için güncelleyin. HF README frontmatter'ını koruyun. Changelog zaman damgalarında UTC kullanın.

### Yararlı katkılar

Rol ve donanım bağlamıyla yeniden üretilebilen hata raporu, küçük CPU testi, pahalı işlemlerden önce açık uyarı, güvenli iş durdurma, okunabilir DE/EN/TR belgeleri veya kesin model uyumluluğu bulgusu yararlıdır. Yeni bağımlılık ya da işçi ancak izinleri, hata koşulları, iptal yolu ve maliyeti açıksa faydalıdır. İncelenmemiş yapay zeka kodunu güvenlik düzeltmesi diye sunmayın.

Güvenlik açıklarını herkese açık exploit issue'sunda değil, [`SECURITY.md`](SECURITY.md) uyarınca **özel kanaldan** bildirin.

</details>

---
