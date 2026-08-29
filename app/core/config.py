import os
from functools import lru_cache
from typing import Optional

from pydantic import BaseModel


class Settings(BaseModel):
    # Allgemein
    app_name: str = "Care-OS"
    data_dir: str = os.environ.get("CAREOS_DATA_DIR", "/opt/care-os/data")
    db_path: str = os.environ.get(
        "CAREOS_DB_PATH", "/opt/care-os/data/care-os.db"
    )
    web_host: str = os.environ.get("CAREOS_WEB_HOST", "0.0.0.0")
    web_port: int = int(os.environ.get("CAREOS_WEB_PORT", "8099"))

    # Sensor-Backend: "home_assistant", "mqtt" oder "both"
    sensor_backend_mode: str = os.environ.get("CAREOS_BACKEND_MODE", "both")

    # Home Assistant
    ha_base_url: Optional[str] = os.environ.get("CAREOS_HA_URL")
    ha_token: Optional[str] = os.environ.get("CAREOS_HA_TOKEN")

    # MQTT (Standalone bzw. zusaetzlich zu HA, z.B. Zigbee2MQTT direkt)
    mqtt_host: Optional[str] = os.environ.get("CAREOS_MQTT_HOST")
    mqtt_port: int = int(os.environ.get("CAREOS_MQTT_PORT", "1883"))
    mqtt_username: Optional[str] = os.environ.get("CAREOS_MQTT_USERNAME")
    mqtt_password: Optional[str] = os.environ.get("CAREOS_MQTT_PASSWORD")
    mqtt_topic_prefix: str = os.environ.get("CAREOS_MQTT_PREFIX", "zigbee2mqtt")

    # Telegram-Benachrichtigung
    telegram_bot_token: Optional[str] = os.environ.get("CAREOS_TELEGRAM_TOKEN")
    telegram_chat_ids: str = os.environ.get("CAREOS_TELEGRAM_CHAT_IDS", "")

    # Baseline-Lernfenster in Tagen
    baseline_window_days: int = int(os.environ.get("CAREOS_BASELINE_DAYS", "14"))

    # Wie oft die Routine-Checks laufen (Minuten)
    check_interval_minutes: int = int(
        os.environ.get("CAREOS_CHECK_INTERVAL_MINUTES", "15")
    )

    def telegram_chat_id_list(self) -> list[str]:
        return [c.strip() for c in self.telegram_chat_ids.split(",") if c.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
