# For the lazy ones

Two docs if you need them: [`docs/WEB_AGENT_PROMPT.md`](docs/WEB_AGENT_PROMPT.md) or [`docs/MCP.md`](docs/MCP.md).

---

<details>
<summary> 🇩🇪 Deutsch </summary>

HF-Login > privaten Space starten > `AGENT_HF_TOKEN` mit **genau den nötigen Space-Rechten** setzen > zufälligen `AGENT_OWNER_KEY` lokal erzeugen und im Space setzen > beides dem Agenten über einen **sicheren lokalen Secret-Kanal** geben, zum Beispiel eine Datei mit `chmod 600`. Nicht in den Chat posten.

Jetzt einem Agenten wie auf Arena.ai sagen: **„Hier ist mein Space. Lies die Docs, prüfe CPU/RAM, mach erst einen kleinen CPU-Job. Wenn nötig, erstelle einen PR, aber merge nicht. GPU, Downloads und Löschen nur mit meinem GO. Let's rock!“**

`AGENT_HF_TOKEN` braucht Schreibrecht auf das Space-Repo für PRs und passende Leserechte für private Daten. Der Owner-Key verifiziert App-Owner-Aktionen. **Nach der Arbeit:** alten HF-Token bei HF widerrufen, dort neuen erstellen, Owner-Key im Space wechseln. Die neuen Werte bleiben beim Owner, nicht beim Agenten.

`warm` heißt nicht gratis. Wer ohne Docs sofort FLUX, Qwen und Wan auf GPU jagt, darf sich über die Rechnung nicht wundern. 😄

</details>

---

<details>
<summary> 🇬🇧 English </summary>

HF login > start a private Space > set `AGENT_HF_TOKEN` with **only the Space permissions needed** > generate a random `AGENT_OWNER_KEY` locally and set it on the Space > give both to your agent through a **secure local secret channel**, such as a file with `chmod 600`. Do not paste them into chat.

Now tell an agent, for example on Arena.ai: **"Here is my Space. Read the docs, check CPU/RAM and start with a small CPU job. Create a PR if needed, but do not merge. GPU, downloads and deletion need my GO. Let's rock!"**

`AGENT_HF_TOKEN` needs Space-repo write access for PRs and suitable read access for private data. The owner key verifies app-owner actions. **When done:** revoke the old HF token at HF, create a new one there and change the owner key on the Space. Keep the new values away from the agent.

`warm` does not mean free. Skip the docs and send FLUX, Qwen and Wan straight to GPU? The bill is yours. 😄

</details>

---

<details>
<summary> 🇹🇷 Türkçe </summary>

HF ile giriş yap > özel Space aç > **yalnızca gerekli Space izinleriyle** `AGENT_HF_TOKEN` ayarla > yerelde rastgele `AGENT_OWNER_KEY` üretip Space'e ekle > ikisini ajana **güvenli yerel gizli bilgi kanalıyla** ver, örneğin `chmod 600` izinli dosyayla. Sohbete yapıştırma.

Şimdi Arena.ai gibi bir yerdeki ajana şunu söyle: **"Space'im burada. Belgeleri oku, CPU/RAM'i kontrol et ve küçük bir CPU işiyle başla. Gerekirse PR aç ama birleştirme. GPU, indirme ve silme için benden GO al. Let's rock!"**

PR açmak için `AGENT_HF_TOKEN` Space deposunda yazma izni, özel verileri okumak için uygun okuma izni gerektirir. Sahip anahtarı uygulamadaki sahip işlemlerini doğrular. **İş bitince:** eski HF token'ı HF'de iptal et, orada yenisini üret ve Space'teki sahip anahtarını değiştir. Yeni değerleri ajana verme.

`warm` ücretsiz demek değildir. Belgeleri okumadan FLUX, Qwen ve Wan'ı doğrudan GPU'ya gönderirsen faturaya şaşırma. 😄

</details>
