import os
from functools import lru_cache
from typing import Optional

from pydantic import BaseModel


class Settings(BaseModel):
    # Allgemein
    app_name: str = "WohnWohlPlus"
    data_dir: str = os.environ.get("WWP_DATA_DIR", "/opt/wohnwohlplus/data")
    db_path: str = os.environ.get(
        "WWP_DB_PATH", "/opt/wohnwohlplus/data/wohnwohlplus.db"
    )
    web_host: str = os.environ.get("WWP_WEB_HOST", "0.0.0.0")
    web_port: int = int(os.environ.get("WWP_WEB_PORT", "8099"))

    # Sensor-Backend: "home_assistant", "mqtt" oder "both"
    sensor_backend_mode: str = os.environ.get("WWP_BACKEND_MODE", "both")

    # Home Assistant
    ha_base_url: Optional[str] = os.environ.get("WWP_HA_URL")
    ha_token: Optional[str] = os.environ.get("WWP_HA_TOKEN")

    # MQTT (Standalone bzw. zusaetzlich zu HA, z.B. Zigbee2MQTT direkt)
    mqtt_host: Optional[str] = os.environ.get("WWP_MQTT_HOST")
    mqtt_port: int = int(os.environ.get("WWP_MQTT_PORT", "1883"))
    mqtt_username: Optional[str] = os.environ.get("WWP_MQTT_USERNAME")
    mqtt_password: Optional[str] = os.environ.get("WWP_MQTT_PASSWORD")
    mqtt_topic_prefix: str = os.environ.get("WWP_MQTT_PREFIX", "zigbee2mqtt")

    # Telegram-Benachrichtigung
    telegram_bot_token: Optional[str] = os.environ.get("WWP_TELEGRAM_TOKEN")
    telegram_chat_ids: str = os.environ.get("WWP_TELEGRAM_CHAT_IDS", "")

    # Baseline-Lernfenster in Tagen
    baseline_window_days: int = int(os.environ.get("WWP_BASELINE_DAYS", "14"))

    # Wie oft die Routine-Checks laufen (Minuten)
    check_interval_minutes: int = int(
        os.environ.get("WWP_CHECK_INTERVAL_MINUTES", "15")
    )

    # --- Sicherheit: Web-UI-Login ---
    # NICHT die eigentliche Quelle der Wahrheit fuers Login-Passwort - das
    # ist ein Hash in der DB (siehe app/core/db.py::_seed_admin_password),
    # damit eine Aenderung per UI sofort wirkt statt einen Neustart zu
    # brauchen. Dieser Wert wird NUR beim allerersten Start als
    # abweichender Startwert beruecksichtigt, falls gesetzt - ist er leer,
    # startet die App mit dem Standardpasswort 'admin'.
    admin_password: Optional[str] = os.environ.get("WWP_ADMIN_PASSWORD")
    # Signierschluessel fuer das Session-Cookie. Ohne festen Wert wuerde
    # bei jedem Neustart ein neuer Zufallswert erzeugt und alle
    # angemeldeten Sitzungen wuerden ungueltig - daher vom Install-Script
    # ebenfalls einmalig generiert und persistiert.
    session_secret: Optional[str] = os.environ.get("WWP_SESSION_SECRET")

    # --- Watchdog / Geraete-Offline-Erkennung ---
    # Nach wie vielen Stunden ohne jegliches Signal ein einzelnes Geraet
    # als "offline" gemeldet wird (Batterie leer, WLAN/Zigbee-Verbindung
    # verloren o.ae.).
    device_offline_hours: int = int(os.environ.get("WWP_DEVICE_OFFLINE_HOURS", "24"))
    # Nach wie vielen Stunden OHNE JEGLICHES Event von einem ganzen
    # Backend (Home Assistant oder MQTT) das als "Backend vermutlich
    # ausgefallen" gemeldet wird - unabhaengig von einzelnen Geraeten.
    # Bewusst grosszuegig (Default 12h), damit eine ruhige Nacht mit wenig
    # Bewegung nicht faelschlich als Ausfall gemeldet wird.
    backend_silence_alert_hours: int = int(
        os.environ.get("WWP_BACKEND_SILENCE_HOURS", "12")
    )

    # --- Trend-Erkennung (schleichender Aktivitaetsrueckgang) ---
    # Vergleicht den Aktivitaets-Schnitt der letzten trend_recent_days
    # Tage mit dem Schnitt der trend_baseline_days Tage DAVOR - getrennt
    # von der akuten "heute nichts erkannt"-Pruefung, die schnelle
    # Tagesausfaelle findet, waehrend dies auf einen langsamen Rueckgang
    # ueber Wochen zielt (z.B. beginnende Gebrechlichkeit).
    trend_recent_days: int = int(os.environ.get("WWP_TREND_RECENT_DAYS", "7"))
    trend_baseline_days: int = int(os.environ.get("WWP_TREND_BASELINE_DAYS", "21"))
    # Ab welchem Verhaeltnis (recent/baseline) ein Rueckgang als
    # auffaellig gilt - 0.5 = mindestens 50% weniger Aktivitaet.
    trend_decline_factor: float = float(os.environ.get("WWP_TREND_DECLINE_FACTOR", "0.5"))
    # Baseline muss mindestens so viel Aktivitaet/Tag im Schnitt gehabt
    # haben, sonst ist die Datenbasis zu duenn fuer eine sinnvolle Aussage.
    trend_min_baseline_avg: float = float(os.environ.get("WWP_TREND_MIN_BASELINE_AVG", "1.0"))

    # --- Sturzerkennung & Notruf-Eskalationskette (Feature 2) ---
    # Basis-URL, unter der das Dashboard fuer Angehoerige erreichbar ist -
    # wird fuer die Bestaetigen-/Abbrechen-Links in den Telegram-Nachrichten
    # gebraucht. Ohne diesen Wert wird versucht, die Container-IP zur
    # Laufzeit zu ermitteln (siehe escalation_engine.py) - fuer
    # zuverlaessige Links aber ausdruecklich empfohlen, ihn zu setzen.
    public_base_url: Optional[str] = os.environ.get("WWP_PUBLIC_URL")

    def telegram_chat_id_list(self) -> list[str]:
        return [c.strip() for c in self.telegram_chat_ids.split(",") if c.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
