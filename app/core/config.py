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
