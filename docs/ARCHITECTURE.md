# Architektur

## Ueberblick

```
┌───────────────────────────────────────────────────┐
│  Web-UI (FastAPI + Jinja2)  – /  /person/{id}  /settings │
├───────────────────────────────────────────────────┤
│  RoutineEngine (app/services/routine_engine.py)    │
│   - record_event(): Reading speichern + Baseline   │
│     fortschreiben                                  │
│   - check_morning_activity(): Aufsteh-Anomalie     │
│   - check_night_bathroom_frequency(): naechtliche  │
│     Bad-Frequenz-Fruehwarnung                      │
├───────────────────────────────────────────────────┤
│  CareOsRuntime (app/core/scheduler.py)             │
│   - startet alle konfigurierten Backends als       │
│     Hintergrund-Tasks                              │
│   - APScheduler-Job ruft periodisch die Checks auf │
├───────────────────────────────────────────────────┤
│  SensorBackend-Interface (app/adapters/base.py)    │
│   ┌─────────────────────┐  ┌─────────────────────┐│
│   │ HomeAssistantBackend │  │    MqttBackend      ││
│   │ REST (Discovery) +   │  │ aiomqtt, Topic-Praefix││
│   │ WebSocket (Events)   │  │ z.B. zigbee2mqtt/#  ││
│   └─────────────────────┘  └─────────────────────┘│
├───────────────────────────────────────────────────┤
│  SQLite (SQLModel): Person, Device, Reading,       │
│  BaselineBucket, Alert                             │
├───────────────────────────────────────────────────┤
│  Notifier (app/services/notifier.py): Telegram     │
└───────────────────────────────────────────────────┘
```

## Warum ein Adapter-Interface?

`RoutineEngine` und `CareOsRuntime` kennen nur `SensorEvent` (normalisiert:
`external_id`, `state`, `occurred_at`). Sie wissen nicht, ob das Event von
Home Assistant oder direkt per MQTT kam. Beide Backends koennen gleichzeitig
laufen (`WWP_BACKEND_MODE=both`) - ein `Device` wird ueber sein `backend`-
Feld und seine `external_id` eindeutig einer Quelle zugeordnet. Das erlaubt
z.B. Bewegungsmelder direkt per Zigbee2MQTT/MQTT einzubinden, waehrend
Tuerschloss-Status weiterhin ueber Home Assistant kommt.

## Datenmodell

| Tabelle          | Zweck                                                        |
|-------------------|---------------------------------------------------------------|
| `person`          | Betreute Person, inkl. Aufsteh-Erwartung & Alert-Schwellwerte |
| `device`           | Sensor, gemapped auf HA-Entity oder MQTT-Topic, gehoert einer Person |
| `reading`          | Rohes Sensor-Event (Zeitreihe)                                |
| `baselinebucket`   | Aggregierte Aktivitaetswahrscheinlichkeit je Person/Wochentyp/Stunde |
| `alert`            | Erzeugte Warnung inkl. Bestaetigungsstatus                    |

`reading` kann bei Bedarf per Retention-Job (nicht Teil des MVP) gekuerzt
werden, ohne die gelernte Baseline in `baselinebucket` zu verlieren.

## Feature-Umfang dieser Version (MVP)

Enthalten:
- Bewegungsprofile pro Person, gelernt aus Bewegungs-/Tuer-/Bett-Sensoren
- "Keine morgendliche Aktivitaet"-Alert
- Naechtliche Bad-Frequenz-Fruehwarnung (nicht-diagnostisch formuliert)
- Telegram-Benachrichtigung
- Dashboard mit Ampel-Status pro Person
- Login-Schutz fuers Dashboard (Session-Cookie; Passwort-Hash liegt in der
  DB, nicht in .env - Standard 'admin', per UI unter Einstellungen sofort
  aenderbar ohne Neustart)
- Geraete-Offline-Erkennung (Sensor meldet sich lange nicht mehr)
- Backend-Watchdog (ganzes HA-/MQTT-Backend sendet lange keine Events mehr,
  inkl. Entwarnung bei Wiederherstellung)
- Live-Sensor-Auswahl im Setup: `GET /settings/discover-entities` baut eine
  kurzlebige Verbindung zum konfigurierten Backend auf und liefert die
  verfuegbaren Sensoren als JSON (nutzt `SensorBackend.discover_entities()`,
  das schon vorher existierte, war aber nicht ans UI angebunden) - das
  Sensor-Formular fuellt `external_id`/`name` daraus per Dropdown statt
  manueller Eingabe.
- **Feature 2: Sturzerkennung & Notruf-Eskalationskette**
  (`app/services/escalation_engine.py`): Sensor mit `DeviceKind.FALL_DETECTION`
  ausgeloest -> Licht an + optionale Durchsage (best effort, `call_service()`
  jetzt in HA-/MQTT-Adapter implementiert) -> Notfallkontakte der Reihe
  nach (Prioritaet) per Telegram benachrichtigen, mit Link auf eine
  oeffentliche (nicht eingeloggte) Statusseite `/emergency/{id}?token=...`
  zum Bestaetigen/Abbrechen -> Timeout ohne Reaktion eskaliert zum
  naechsten Kontakt -> alle Kontakte erschoepft UND ein Smart-Lock-Entity
  konfiguriert -> Tuer wird entriegelt. Ohne konfiguriertes Lock passiert
  am Ende physisch nichts von selbst (sicherer Default). Komplett
  audit-geloggt (`EscalationLogEntry`). Konfiguration pro Person unter
  Einstellungen (Ankerpunkt `#eskalation`), inkl. Notfallkontakt-Verwaltung.
  Bestaetigen-/Abbrechen-Aktionen sind bewusst NUR per POST ausloesbar
  (nicht per GET), damit Link-Vorschau-Bots in Messenger-Apps keine
  versehentliche Aktion ausloesen - die GET-Statusseite zeigt nur an und
  bietet Buttons/Formulare fuer die eigentliche Aktion.
- **Test-Alarm-Modus:** `EscalationEngine.handle_fall_event(..., is_test=True)`
  durchlaeuft dieselbe Kette wie ein echter Sturz (Licht, Durchsage,
  Kontakt-Benachrichtigung mit "TEST-ALARM"-Praefix), aber
  `_exhaust_escalation()` fuehrt bei `event.is_test=True` NIEMALS die
  echte `call_service("lock", "unlock", ...)`-Aktion aus, unabhaengig
  von der Konfiguration - dedizierter Test dafuer
  (`test_test_alarm_never_actually_unlocks_door`). Ausloesbar per
  `POST /settings/person/{id}/test-alarm`, findet den ersten
  `FALL_DETECTION`-Sensor der Person automatisch.
- **HA-Aktions-Picker:** `discover_entities()` akzeptiert jetzt einen
  optionalen `domains`-Filter (`SENSOR_DOMAINS` fuer den Sensor-Picker,
  `ACTION_DOMAINS = {light, lock, media_player}` fuer die Eskalations-
  Konfigfelder) - derselbe `/settings/discover-entities`-Endpoint bedient
  beide Picker-Arten ueber den zusaetzlichen Query-Parameter `domains`.
- **Trend-Erkennung** (`RoutineEngine.check_activity_trend()`): vergleicht
  Tagesaktivitaet der letzten `trend_recent_days` mit den
  `trend_baseline_days` davor, Alert-Typ `GENERAL_INACTIVITY` (war im
  Modell schon vorbereitet, jetzt implementiert). Dedupe ueber 7 Tage
  via neuer generischer `_alert_already_sent_recently()`-Hilfsfunktion.
- **Woechentlicher Ruhebericht** (`RoutineEngine.maybe_send_weekly_report()`):
  Zeitpunkt des letzten Versands liegt in der neuen generischen
  `AppSetting`-Tabelle (Key-Value, urspruenglich fuers Admin-Passwort
  gebaut, jetzt zweitverwendet), Versand-Fehler markieren NICHT als
  gesendet (naechster Check versucht's erneut statt eine Woche zu
  verpassen).

Bewusst NICHT enthalten (naechste Ausbaustufe, siehe Projekt-Issues):
- Weitere Notify-Kanaele (ntfy, E-Mail) - `Notifier`-Interface ist dafuer
  vorbereitet (`app/services/notifier.py`).
- Interaktives Setup-Wizard (whiptail) im Host-Script - aktuell nicht-
  interaktiv mit sinnvollen Defaults + Env-Var-Overrides.
- CSRF-Schutz fuer die Formulare - aktuell nur Session-Login, kein
  Formular-Token. Fuer reinen LAN-Betrieb ein akzeptables Risiko, sollte
  aber nachgeruestet werden, falls das Dashboard je ueber das Heimnetz
  hinaus erreichbar gemacht wird.

## Schema-Migrationen (Alembic)

Seit dieser Version verwaltet Alembic das Datenbankschema statt eines
blinden `SQLModel.metadata.create_all()`. `app/core/db.py::init_db()`
ruft beim Start automatisch `alembic upgrade head` auf (programmatisch,
kein manueller Schritt noetig) - sowohl bei einer frischen als auch bei
einer bereits migrierten DB (idempotent).

- `alembic.ini` + `migrations/` liegen im Repo-Root (nicht in `app/`),
  da `APP_DIR` beim Deployment der komplette Repo-Inhalt ist.
- `migrations/env.py` liest den DB-Pfad aus denselben Settings wie die
  App selbst (`WWP_DB_PATH`), nicht aus einer separaten URL in
  `alembic.ini` - Migrationen laufen garantiert gegen dieselbe DB.
- `render_as_batch=True`, da SQLite `ALTER TABLE` nur eingeschraenkt
  unterstuetzt (Spalten hinzufuegen etc. brauchen den Batch-Modus).
- **Neue Migration erzeugen** (nach Modell-Änderung):
  ```bash
  cd /opt/wohnwohlplus
  .venv/bin/alembic revision --autogenerate -m "beschreibung"
  ```
  Die generierte Datei in `migrations/versions/` IMMER manuell
  gegenlesen - Autogenerate erkennt nicht alles zuverlaessig (z.B.
  reine Datentyp-Aenderungen ohne Spaltenumbenennung).
- Das Mako-Template (`migrations/script.py.mako`) wurde um
  `import sqlmodel` ergaenzt - ohne das wirft eine generierte Migration
  mit SQLModel-Spaltentypen (z.B. `AutoString`) einen `NameError`.

## Zeitzone

Alle Zeitstempel (`Reading.occurred_at`, `Alert.created_at`) werden bewusst
als **naive lokale Systemzeit** gespeichert, nicht UTC - die Check-Logik
("um 7 Uhr aufstehen") rechnet in Wanduhrzeit. Das Install-Script setzt die
Container-Zeitzone (Default `Europe/Berlin`, per `CONTAINER_TZ` aenderbar).
