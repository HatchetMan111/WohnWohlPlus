from app.adapters.base import DiscoveredEntity, SensorBackend, SensorEvent
from app.adapters.homeassistant import HomeAssistantBackend
from app.adapters.mqtt_adapter import MqttBackend
from app.core.config import Settings

__all__ = [
    "SensorBackend",
    "SensorEvent",
    "DiscoveredEntity",
    "HomeAssistantBackend",
    "MqttBackend",
    "build_backends",
]


def build_backends(settings: Settings) -> list[SensorBackend]:
    """Baut die Liste aktiver Backends gemaess CAREOS_BACKEND_MODE
    ('home_assistant', 'mqtt' oder 'both'). Beide Backends laufen parallel
    und liefern in dasselbe normalisierte SensorEvent-Format - Geraete
    werden ueber ihre external_id (HA entity_id bzw. MQTT-Topic) in der
    Device-Tabelle eindeutig einem Backend zugeordnet."""
    backends: list[SensorBackend] = []
    mode = settings.sensor_backend_mode.lower()

    if mode in ("home_assistant", "both"):
        if settings.ha_base_url and settings.ha_token:
            backends.append(HomeAssistantBackend(settings.ha_base_url, settings.ha_token))
        elif mode == "home_assistant":
            raise ValueError(
                "CAREOS_BACKEND_MODE=home_assistant erfordert CAREOS_HA_URL und CAREOS_HA_TOKEN"
            )

    if mode in ("mqtt", "both"):
        if settings.mqtt_host:
            backends.append(
                MqttBackend(
                    host=settings.mqtt_host,
                    port=settings.mqtt_port,
                    username=settings.mqtt_username,
                    password=settings.mqtt_password,
                    topic_prefix=settings.mqtt_topic_prefix,
                )
            )
        elif mode == "mqtt":
            raise ValueError("CAREOS_BACKEND_MODE=mqtt erfordert CAREOS_MQTT_HOST")

    return backends
