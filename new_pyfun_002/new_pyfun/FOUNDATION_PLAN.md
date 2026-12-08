# new_pyfun: Stand der Low-Level-Fundamente

Lokale Arbeitskopie. Keine Tests durchgeführt. Kein Serverkontakt und keine PR. `main.py` validiert nur die Konfiguration und verweigert den App-Start ausdrücklich. `app/app.py` und `app/.pyfun` sind unverbundene Referenzkopien mit fehlenden app-Imports. Nicht als startbereiten oder sicheren Dienst anbieten.

## Neu geschrieben

`config_handler.py` akzeptiert nur explizit übergebene Werte. `main.py` liest ausschließlich erlaubte ENV-Namen, optional eine explizit gewählte lokale `.env` mit Modus 0600. Lokaler Modus darf ohne HF-Token und OAuth-sub bestehen, aber es startet damit kein HTTP-Dienst. Space-Modus verlangt Token und Owner-sub. Positive Limits sind nötig.

`postgresql.py` nutzt explizite DSN, TLS mit geprüftem Zertifikat, Pool mit Grenzen und einen Transaktionskontext. Kein impliziter Query-Retry, kein globaler Pool-Neustart, keine DSN im Log. Der Neon-idle-Parameter bleibt als begrenzte Pool-Einstellung erhalten. DDL in `schema.sql` muss ein Operator ausdrücklich anwenden.

`user_handler.py` und `access_control.py` nutzen denselben PostgreSQL-Store. Sessions sind zufällige Tokens, in der DB nur gehasht; Rollenprüfungen beruhen auf dem validierten Principal. `security.py` hat einen Guard, der DB-Ausfälle als Deny behandelt. Es gibt bewusst noch **keinen Login- oder Provisioning-Endpunkt**, keine HF-Identitätsbrücke und keine Freigabe für externe HTTP-Clients.

`encryption.py` verwendet AES-GCM mit obligatorischem Kontext als AAD. Datei-Entschlüsselung prüft die Authentizität vor der Ausgabe; das neue Format ist nicht mit alten Ciphertexten kompatibel. Dateien sind momentan auf 16 MiB begrenzt und werden für diese Operation in den RAM gelesen. `trace.py` loggt keine Argumente, Ergebnisse oder Exception-Nachrichten. `debug.py` liest keine Umgebungsdaten mehr. `.gitignore` schließt lokale Daten aus; `requirements.txt` ist nur eine ungesperrte Entwicklungsliste.

## Vor Freigabe erforderlich

Datenbankschema und Rechte sorgfältig reviewen. Sichere Erstanlage eines lokalen Principals und Prüfung von Passwort- oder externem Identitätsnachweis entscheiden. GO und Widerruf samt Joblimits als verbindlichen Kern implementieren. Guard vor *jeden* REST-, MCP-, CLI- und Gradio-Aufruf setzen. Keine aus dem Client übernommene user_id. Auth-Token vom Bootstrap nicht an die komplette App oder Logs geben. Crypto-Migration und große Dateien separat planen. Vor Betrieb Versions-Lock mit Hashes, CPU-Tests auf einem ausdrücklich freigegebenen Server und Review der alten app-Module. Keine GPU ohne Einzel-Go.

Das alte ZIP `new_pyfun_Arbeitsstand.zip` ist veraltet und enthält diese Änderungen noch nicht.
