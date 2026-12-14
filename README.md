# WohnWohlPlus

Lokaler Angehörigen-Wächter & Bewegungsprofil-Dienst für ältere Menschen im
eigenen Zuhause. Läuft vollständig lokal in einem LXC-Container auf Proxmox,
ohne Cloud-Abhängigkeit. Nutzt passive Sensoren (Bewegung, Tür, Bett) statt
Kamera – über Home Assistant **und/oder** direkt per MQTT.

**Feature 1 – Bewegungsprofile:** lernt Bewegungsmuster und benachrichtigt
die Familie bei Abweichungen per Telegram – z.B. "keine morgendliche
Aktivität" oder "auffällig häufige nächtliche Bad-Besuche".

**Feature 2 – Sturzerkennung & Notruf-Eskalationskette:** mmWave-
Sturzsensor löst aus → Licht an + Durchsage → Notfallkontakte der Reihe
nach benachrichtigen → bei Bestätigungsverzug automatische Tür-
Entriegelung für den Rettungsdienst (nur falls explizit konfiguriert).
Siehe Abschnitt "Feature 2" weiter unten sowie
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

> ⚠️ **Wichtiger Hinweis**
>
> WohnWohlPlus ist ein privates, selbst betriebenes Hobby-/Community-Projekt
> und **kein zugelassenes Medizinprodukt und kein zertifiziertes
> Hausnotrufsystem**. Alle Auswertungen basieren auf statistischen
> Bewegungsmustern, nicht auf medizinischem Fachwissen – Alerts sind
> **Hinweise, keine Diagnosen** und können durch Sensorausfälle, WLAN-/
> Stromausfälle, Fehlkonfiguration oder Softwarefehler ausbleiben oder
> verzögert eintreffen. Verlasst euch bei akuten Notfällen **immer**
> zusätzlich auf den regulären Notruf (in Deutschland: **112**) und nicht
> allein auf diese Software. Nutzung auf eigene Verantwortung; die
> Betreiber:innen des jeweiligen Setups sind dafür verantwortlich, dass die
> beobachtete Person über die Überwachung informiert ist bzw. dieser
> zugestimmt hat.

## Installation

Auf dem Proxmox-Host als root:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/HatchetMan111/WohnWohlPlus/main/ct/wohnwohlplus.sh)"
```

> Das Installations-Script wird per `curl | bash` von `main` geladen und als
> root ausgeführt — nur auf vertrauten Systemen verwenden. Optional lässt sich
> die Integrität per `INSTALL_SCRIPT_SHA256` (SHA-256 des Install-Scripts)
> vor der Ausführung prüfen.

Das erstellt einen Debian-LXC (automatisch `debian-13-standard` auf PVE 9 bzw.
`debian-12-standard` auf PVE 8; Standard: 2 vCPU, 2 GB RAM, 8 GB Disk,
`onboot: 1`), installiert WohnWohlPlus darin und richtet es als systemd-Service
ein. Am Ende zeigt das Script die Web-UI-URL und ein generiertes
Admin-Startpasswort an.

### Optionen (vor dem Aufruf als Umgebungsvariable setzen)

| Variable         | Default        | Bedeutung                          |
|-------------------|----------------|-------------------------------------|
| `CTID`             | nächste freie ID | Container-ID                      |
| `CT_CORES`         | `2`            | vCPUs                               |
| `CT_MEMORY`        | `2048`         | RAM in MB                           |
| `CT_DISK_GB`       | `8`            | Disk in GB                          |
| `CT_STORAGE`       | `local-lvm`    | Proxmox-Storage für den Container   |
| `CT_BRIDGE`        | `vmbr0`        | Netzwerk-Bridge                     |
| `CONTAINER_TZ`     | `Europe/Berlin`| Zeitzone (wichtig für die Aufsteh-/Nacht-Checks!) |
| `WWP_WEB_PORT`  | `8099`         | Web-UI-Port                         |
| `CT_TEMPLATE_NAME` | auto (13→12) | Template-Name, leer = automatisch PVE 9/8 |
| `INSTALL_SCRIPT_SHA256` | leer | Optional: SHA-256-Prüfung des Install-Scripts |

Beispiel mit mehr Ressourcen und eigener CTID:

```bash
CTID=150 CT_MEMORY=4096 bash -c "$(curl -fsSL https://raw.githubusercontent.com/HatchetMan111/WohnWohlPlus/main/ct/wohnwohlplus.sh)"
```

## Ersteinrichtung nach der Installation

1. **Login:** Die Installation generiert ein Zufalls-Startpasswort für den
   Benutzer `admin` und zeigt es am Ende der Ausgabe (und im Install-Log).
   Direkt nach dem ersten Einloggen unter *Einstellungen → Login-Passwort*
   ändern – das Dashboard zeigt so lange einen Hinweis-Banner an, bis das
   erledigt ist. Die Änderung wirkt sofort (in der Datenbank gespeichert,
   kein `systemctl restart` nötig).
2. **Home Assistant verbinden:** In Home Assistant unter *Profil (unten
   links) → Sicherheit → Langlebige Zugangs-Token → Token erstellen* einen
   neuen Token generieren. Dann in `/opt/wohnwohlplus/.env` (im Container)
   eintragen:
   - `WWP_HA_URL=http://<HA-IP-oder-Hostname>:8123` (ohne `/` am Ende)
   - `WWP_HA_TOKEN=<der generierte Token>`
   - Für MQTT/Zigbee2MQTT direkt (auch ohne HA nutzbar): `WWP_MQTT_HOST` etc.
   - Danach: `systemctl restart wohnwohlplus`
3. **Telegram-Benachrichtigung:** Bot über [@BotFather](https://t.me/BotFather)
   anlegen, Token in `WWP_TELEGRAM_TOKEN`, eigene Chat-ID in
   `WWP_TELEGRAM_CHAT_IDS` (mehrere kommagetrennt möglich). Dieser Kanal
   wird auch für die Watchdog-Meldungen genutzt (siehe unten).
4. **Web-UI öffnen** (`http://<Container-IP>:8099`) → einloggen →
   *Einstellungen* → Person anlegen → beim Sensor-Formular auf
   **"Verfügbare Sensoren laden"** klicken – lädt live alle Sensoren aus
   Home Assistant (bzw. MQTT) und lässt sie per Dropdown auswählen, statt
   die `entity_id`/das MQTT-Topic von Hand abzutippen. Name wird dabei
   automatisch vorausgefüllt, Raum weiterhin frei eintragbar. Voraussetzung
   ist, dass `WWP_HA_URL`/`WWP_HA_TOKEN` bzw. `WWP_MQTT_HOST` schon aus
   Schritt 2 eingetragen und der Dienst neu gestartet wurde.
   bzw. MQTT-Topic).

## Feature 2: Sturzerkennung & Notruf-Eskalationskette

Voraussetzung: ein mmWave-Sturzsensor (z.B. Aqara FP2), als HA- oder
MQTT-Entity in Home Assistant/Zigbee2MQTT eingebunden.

1. **Sensor anlegen:** Unter Einstellungen → "Neuer Sensor" → Art
   `fall_detection` wählen, Person zuordnen (per "Verfügbare Sensoren
   laden" auswählbar wie jeder andere Sensor).
2. **Notfallkontakte anlegen:** Unter Einstellungen → "Notfallkontakte" →
   Name + Telegram-Chat-ID + Priorität (0 = wird zuerst benachrichtigt).
   Die eigene Chat-ID findet man z.B. über den Telegram-Bot
   [@userinfobot](https://t.me/userinfobot).
3. **Eskalation konfigurieren:** Unter Einstellungen → "Sturzerkennung &
   Notruf-Eskalation" → Person aufklappen → Häkchen "aktivieren" setzen.
   Optional: Lichter, Durchsage-Service/-Zielgerät und **nur falls
   gewünscht** ein Smart-Lock-Entity für die automatische Notfall-
   Entriegelung – für alle drei gibt's "Laden"-Buttons, die (wie beim
   Sensor-Formular) die passenden HA-Entities live zum Auswählen anbieten.
   **Ohne Lock-Eintrag passiert am Ende der Kette physisch nichts von
   selbst** – das ist Absicht.
4. **WWP_PUBLIC_URL setzen:** In `/opt/wohnwohlplus/.env` die unter
   Angehörigen erreichbare Adresse eintragen, z.B.
   `WWP_PUBLIC_URL=http://192.168.1.50:8099` – wird für die
   Bestätigen-/Abbrechen-Links in den Telegram-Nachrichten gebraucht.
   Ohne diesen Wert versucht die App, die Container-IP selbst zu
   ermitteln (funktioniert meist, ist aber weniger zuverlässig).
5. **Test-Alarm auslösen:** Im selben Panel gibt's pro Person einen
   🧪-Button, der die komplette Kette einmal wirklich durchspielt (Licht,
   Durchsage, Telegram an den ersten Kontakt) – **ohne dass am Ende
   jemals wirklich die Tür entriegelt wird**, selbst wenn ein Lock
   konfiguriert ist. Funktioniert auch, bevor die Eskalation dauerhaft
   aktiviert ist – ideal, um das Setup zu verifizieren, bevor man sich im
   Ernstfall darauf verlässt.

**Ablauf im Ernstfall:** Sturz erkannt → Lichter an + Durchsage (falls
konfiguriert) → erster Kontakt bekommt eine Telegram-Nachricht mit Link
zu einer öffentlichen Statusseite (kein Login nötig) → dort "Ich kümmere
mich darum" oder "Fehlalarm" wählbar → keine Reaktion innerhalb von
`fall_stage_timeout_minutes` (Default 5) → nächster Kontakt → alle
Kontakte ohne Reaktion → Tür wird entriegelt (nur falls konfiguriert) und
alle Kontakte final informiert. Jeder Schritt wird protokolliert und ist
auf der Statusseite nachvollziehbar.

## Watchdog & Geräte-Überwachung

Zwei zusätzliche Sicherheitsebenen, unabhängig von den eigentlichen
Verhaltens-Alerts aus Feature 1 – damit "keine Alerts" nicht fälschlich
als "alles in Ordnung" verstanden wird, wenn in Wahrheit die Technik
ausgefallen ist:

- **Geräte-Offline-Erkennung:** Meldet sich ein Sensor länger als
  `WWP_DEVICE_OFFLINE_HOURS` (Default 24h) gar nicht mehr, kommt ein
  eigener Alert (Batterie/Verbindung prüfen).
- **Backend-Watchdog:** Kommt von einem ganzen Backend (Home Assistant
  oder MQTT) länger als `WWP_BACKEND_SILENCE_HOURS` (Default 12h) gar
  kein Event mehr an, wird die Familie separat gewarnt (Verbindung zu
  HA/MQTT selbst könnte unterbrochen sein) – inklusive Entwarnung, sobald
  wieder Daten ankommen.

## Trend-Erkennung & Wochenbericht

- **Trend-Erkennung:** Vergleicht den Aktivitäts-Schnitt der letzten
  `WWP_TREND_RECENT_DAYS` Tage (Default 7) mit den `WWP_TREND_BASELINE_DAYS`
  Tagen davor (Default 21). Fällt die Aktivität um mehr als
  `WWP_TREND_DECLINE_FACTOR` (Default 50%), kommt ein Hinweis – getrennt
  von der akuten "heute nichts erkannt"-Prüfung, weil ein schleichender
  Rückgang über Wochen (z.B. beginnende Gebrechlichkeit) an einem
  einzelnen Tag noch unauffällig aussehen kann. Höchstens 1x pro Woche.
- **Wöchentlicher Ruhebericht:** Einmal pro Woche kommt automatisch eine
  Zusammenfassung per Telegram – "alles wie erwartet" oder eine kurze
  Übersicht der Hinweise der Woche. Baut auf Dauer mehr Vertrauen auf als
  reine Alarm-Stille, die sich sonst wie "läuft die App überhaupt noch?"
  anfühlen kann.

## Update

Das Host-Script erneut mit derselben `CTID` ausführen – bestehende
Container werden erkannt, nicht neu angelegt; im Container läuft dann
`git pull` + Service-Neustart, die `.env` bleibt unangetastet:

```bash
CTID=<deine-ctid> bash -c "$(curl -fsSL https://raw.githubusercontent.com/HatchetMan111/WohnWohlPlus/main/ct/wohnwohlplus.sh)"
```

Alternativ direkt im Container — nur bei git-geklonten Installationen
(Tarball-Installationen haben kein `.git`). Das Host-Script oben ist der
verlässliche Weg, weil es zusätzlich Abhängigkeiten und die systemd-Unit
aktualisiert:

```bash
pct exec <ctid> -- bash -c "cd /opt/wohnwohlplus && git pull && .venv/bin/pip install -r app/requirements.txt && cp systemd/wohnwohlplus.service /etc/systemd/system/ && systemctl daemon-reload && systemctl restart wohnwohlplus"
```

## Deinstallation

```bash
pct stop <ctid>
pct destroy <ctid>
```

## Fehlersuche

```bash
pct exec <ctid> -- systemctl status wohnwohlplus
pct exec <ctid> -- journalctl -u wohnwohlplus -n 100 --no-pager
```

Installationsfehler mit vollem Trace erneut nachvollziehen:

```bash
pct exec <ctid> -- bash -x /tmp/wohnwohlplus-install.sh
```

## Testprotokoll

**In dieser Entwicklungsumgebung verifiziert** (kein echter Proxmox-Host
verfügbar):
- `python -m pytest app/tests/` → 44/44 Tests grün (Baseline-Lernen,
  Morgen-Alert inkl. Dedupe, Nacht-Bad-Frequenz-Warnung, Trend-Erkennung,
  Wochenbericht, Geräte-Offline-Erkennung, Backend-Watchdog, Passwort-
  Hashing, MQTT-Payload-Parsing, komplette Eskalations-State-Machine
  inkl. Test-Alarm-Modus)
- App-Start ohne konfigurierte Sensoren, `/healthz`, `/`, `/settings`,
  `/person/{id}`, `/emergency/{id}` → alle HTTP 200
- Web-Formulare (Person/Sensor/Kontakt anlegen, Passwort ändern,
  Test-Alarm auslösen) end-to-end gegen laufenden Server getestet
- Live-Sensor-/Aktions-Discovery gegen einen minimalen Fake-HA-Server
  getestet (echte HTTP-Anfrage, korrekte Domain-Filterung für Sensoren
  UND für Licht/Lock/Media-Player getrennt)
- **Komplette Sturz-Eskalationskette gegen einen Fake-HA-Server
  durchgespielt:** Sturz-Event → Licht-Service-Call kam tatsächlich an
  (`POST /api/services/light/turn_on`) → Kontaktliste erschöpft →
  Tür-Entriegelung kam tatsächlich an (`POST /api/services/lock/unlock`)
  → öffentliche Bestätigungsseite ohne Login erreichbar und funktional
- **Test-Alarm-Modus verifiziert:** kompletter Ablauf inkl. Kontakt-
  Benachrichtigung läuft, aber selbst bei konfiguriertem Lock UND
  erschöpfter Kontaktliste erfolgt nachweislich KEINE echte
  Tür-Entriegelung (dedizierter Test dafür)
- **Schema-Migrationen (Alembic):** frische DB von Grund auf über
  `alembic upgrade head` aufgebaut, zweiter Start auf bereits migrierter
  DB idempotent ohne Fehler
- `bash -n` + `shellcheck -S warning` auf beiden Install-Skripten → sauber
- `systemd-analyze verify` auf der Unit-Datei → keine Syntaxfehler

**Vom Nutzer auf dem echten Proxmox-Host zu verifizieren** (bitte Ausgabe
zurückmelden, falls etwas abweicht):

```bash
# 1) Installation
bash -c "$(curl -fsSL https://raw.githubusercontent.com/HatchetMan111/WohnWohlPlus/main/ct/wohnwohlplus.sh)"
# erwartet: Ausgabe endet mit "[ OK ] WohnWohlPlus-Setup abgeschlossen" + URL

# 2) Web-UI im Browser öffnen (URL aus Schritt 1), /settings sollte laden

# 3) Reboot-Test
pct reboot <ctid>
sleep 20
pct exec <ctid> -- systemctl is-active wohnwohlplus     # erwartet: "active"
curl -sf http://<Container-IP>:8099/healthz         # erwartet: {"status":"ok","app":"wohnwohlplus"}

# 4) Feature 2: Test-Alarm nutzen (nachdem Sensor/Kontakt eingerichtet
#    sind, auch OHNE Eskalation dauerhaft zu aktivieren) - Button unter
#    Einstellungen -> Sturzerkennung & Notruf-Eskalation -> Person
#    aufklappen -> "Test-Alarm auslösen". Prüfen: Licht geht an,
#    Telegram-Nachricht (als TEST gekennzeichnet) mit Link kommt an,
#    Link funktioniert ohne Login.
```

## Projektstruktur

```
wohnwohlplus/
├── ct/wohnwohlplus.sh                 # Host-Script: LXC erstellen + Install anstoßen
├── install/wohnwohlplus-install.sh    # Läuft im Container: Deps, App, systemd
├── systemd/wohnwohlplus.service
├── alembic.ini
├── migrations/                    # Alembic-Schema-Migrationen
├── app/
│   ├── main.py                   # FastAPI-Entrypoint
│   ├── core/                     # Config, DB, Scheduler, Auth-Middleware, Security
│   ├── adapters/                 # SensorBackend-Interface, HA- & MQTT-Adapter
│   ├── models/                   # SQLModel-Tabellen (inkl. Eskalation)
│   ├── services/                 # RoutineEngine, EscalationEngine, Notifier
│   ├── api/                      # FastAPI-Routen (App, Auth, Notfall-Links)
│   ├── web/                      # Jinja2-Templates + CSS
│   └── tests/
└── docs/ARCHITECTURE.md
```

## Lizenz

MIT, siehe [LICENSE](LICENSE).
