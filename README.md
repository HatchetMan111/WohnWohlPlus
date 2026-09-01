# WohnWohlPlus

Lokaler Angehörigen-Wächter & Bewegungsprofil-Dienst für ältere Menschen im
eigenen Zuhause. Läuft vollständig lokal in einem LXC-Container auf Proxmox,
ohne Cloud-Abhängigkeit. Nutzt passive Sensoren (Bewegung, Tür, Bett) statt
Kamera – über Home Assistant **und/oder** direkt per MQTT.

**Diese Version (MVP) deckt Feature 1 ab:** Bewegungsprofile lernen und bei
Abweichungen die Familie per Telegram benachrichtigen – z.B. "keine
morgendliche Aktivität" oder "auffällig häufige nächtliche Bad-Besuche".
Die Sturzerkennungs-/Notruf-Kette (Feature 2) ist als nächste Ausbaustufe
architektonisch vorbereitet, siehe [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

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

> **Vor dem ersten Einsatz:** In diesem Repo ist `HatchetMan111/WohnWohlPlus` ein
> Platzhalter. Ersetze ihn in `ct/wohnwohlplus.sh` (Variable `APP_REPO` und
> `INSTALL_SCRIPT_URL`) sowie in diesem README durch deinen tatsächlichen
> GitHub-Benutzernamen/Repo-Namen, sobald du das Repo veröffentlicht hast.

Das erstellt einen Debian-12-LXC (Standard: 2 vCPU, 2 GB RAM, 8 GB Disk,
`onboot: 1`), installiert WohnWohlPlus darin und richtet es als systemd-Service
ein. Am Ende zeigt das Script die Web-UI-URL an.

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

Beispiel mit mehr Ressourcen und eigener CTID:

```bash
CTID=150 CT_MEMORY=4096 bash -c "$(curl -fsSL https://raw.githubusercontent.com/HatchetMan111/WohnWohlPlus/main/ct/wohnwohlplus.sh)"
```

## Ersteinrichtung nach der Installation

1. **Login:** Standard-Zugang ist das Passwort `admin`. Direkt nach dem
   ersten Einloggen unter *Einstellungen → Login-Passwort* ändern – das
   Dashboard zeigt so lange einen Hinweis-Banner an, bis das erledigt ist.
   Die Änderung wirkt sofort (in der Datenbank gespeichert, kein
   `systemctl restart` nötig).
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

## Update

Das Host-Script erneut mit derselben `CTID` ausführen – bestehende
Container werden erkannt, nicht neu angelegt; im Container läuft dann
`git pull` + Service-Neustart, die `.env` bleibt unangetastet:

```bash
CTID=<deine-ctid> bash -c "$(curl -fsSL https://raw.githubusercontent.com/HatchetMan111/WohnWohlPlus/main/ct/wohnwohlplus.sh)"
```

Alternativ direkt im Container:

```bash
pct exec <ctid> -- bash -c "cd /opt/wohnwohlplus && git pull && systemctl restart wohnwohlplus"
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
- `python -m pytest app/tests/` → 12/12 Tests grün (Baseline-Lernen,
  Morgen-Alert inkl. Dedupe, Nacht-Bad-Frequenz-Warnung, MQTT-Payload-Parsing)
- App-Start ohne konfigurierte Sensoren, `/healthz`, `/`, `/settings`,
  `/person/{id}` → alle HTTP 200
- Web-Formulare (Person/Sensor anlegen) end-to-end gegen laufenden Server
  getestet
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
```

## Projektstruktur

```
wohnwohlplus/
├── ct/wohnwohlplus.sh                 # Host-Script: LXC erstellen + Install anstoßen
├── install/wohnwohlplus-install.sh    # Läuft im Container: Deps, App, systemd
├── systemd/wohnwohlplus.service
├── app/
│   ├── main.py                   # FastAPI-Entrypoint
│   ├── core/                     # Config, DB, Scheduler
│   ├── adapters/                 # SensorBackend-Interface, HA- & MQTT-Adapter
│   ├── models/                   # SQLModel-Tabellen
│   ├── services/                 # RoutineEngine, Notifier
│   ├── api/                      # FastAPI-Routen
│   ├── web/                      # Jinja2-Templates + CSS
│   └── tests/
└── docs/ARCHITECTURE.md
```

## Lizenz

MIT, siehe [LICENSE](LICENSE).
