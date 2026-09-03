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

Bewusst NICHT enthalten (naechste Ausbaustufe, siehe Projekt-Issues):
- Weitere Notify-Kanaele (ntfy, E-Mail) - `Notifier`-Interface ist dafuer
  vorbereitet (`app/services/notifier.py`).
- Interaktives Setup-Wizard (whiptail) im Host-Script - aktuell nicht-
  interaktiv mit sinnvollen Defaults + Env-Var-Overrides.
- CSRF-Schutz fuer die Formulare - aktuell nur Session-Login, kein
  Formular-Token. Fuer reinen LAN-Betrieb ein akzeptables Risiko, sollte
  aber nachgeruestet werden, falls das Dashboard je ueber das Heimnetz
  hinaus erreichbar gemacht wird.
- Schema-Migrationen: neue Spalten (z.B. `Alert.device_id`,
  `Device.created_at`) werden nur bei einer FRISCHEN SQLite-DB automatisch
  angelegt (`SQLModel.metadata.create_all()`). Bei einem Update auf eine
  bestehende Installation mit ausgefuellter DB muessten fehlende Spalten
  aktuell manuell nachgezogen werden (z.B. per `ALTER TABLE`) oder die DB
  neu aufgebaut werden - ein echtes Migrationswerkzeug (z.B. Alembic) ist
  fuer eine spaetere Version vorgesehen.

## Zeitzone

Alle Zeitstempel (`Reading.occurred_at`, `Alert.created_at`) werden bewusst
als **naive lokale Systemzeit** gespeichert, nicht UTC - die Check-Logik
("um 7 Uhr aufstehen") rechnet in Wanduhrzeit. Das Install-Script setzt die
Container-Zeitzone (Default `Europe/Berlin`, per `CONTAINER_TZ` aenderbar).
