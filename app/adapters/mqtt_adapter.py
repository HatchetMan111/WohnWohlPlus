import asyncio
import json
import logging
from datetime import datetime
from typing import Optional

import aiomqtt

from app.adapters.base import DiscoveredEntity, EventCallback, SensorBackend, SensorEvent

logger = logging.getLogger("wohnwohlplus.adapters.mqtt")

# Zigbee2MQTT-typische Keys, die auf Bewegung/Kontakt hindeuten.
STATE_KEYS = ("occupancy", "contact", "presence", "state")


class MqttBackend(SensorBackend):
    name = "mqtt"

    def __init__(
        self,
        host: str,
        port: int = 1883,
        username: Optional[str] = None,
        password: Optional[str] = None,
        topic_prefix: str = "zigbee2mqtt",
    ):
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.topic_prefix = topic_prefix.rstrip("/")
        self._stop = False
        self._known_topics: set[str] = set()

    async def connect(self) -> None:
        # Reiner Erreichbarkeits-Check: kurze Verbindung auf- und wieder
        # abbauen, damit Konfigurationsfehler sofort beim Start auffallen
        # statt erst beim ersten listen()-Retry.
        async with aiomqtt.Client(
            hostname=self.host,
            port=self.port,
            username=self.username,
            password=self.password,
        ):
            pass
        logger.info("MQTT-Broker unter %s:%s erreichbar", self.host, self.port)

    async def disconnect(self) -> None:
        self._stop = True

    async def discover_entities(self, domains: Optional[set[str]] = None) -> list[DiscoveredEntity]:
        """Lauscht kurz auf den Prefix und sammelt Topics, unter denen
        bereits Nachrichten gesehen wurden. Fuer eine vollstaendigere
        Geraeteliste kann alternativ die Zigbee2MQTT-Bridge-Topic
        ('<prefix>/bridge/devices') ausgewertet werden."""
        found: dict[str, DiscoveredEntity] = {}
        try:
            async with aiomqtt.Client(
                hostname=self.host, port=self.port,
                username=self.username, password=self.password,
            ) as client:
                await client.subscribe(f"{self.topic_prefix}/#")
                try:
                    async with asyncio.timeout(5):
                        async for message in client.messages:
                            topic = str(message.topic)
                            if topic.endswith("/bridge/devices"):
                                continue
                            if topic not in found:
                                found[topic] = DiscoveredEntity(
                                    external_id=topic,
                                    friendly_name=topic.split("/")[-1],
                                    domain=self.topic_prefix,
                                )
                except TimeoutError:
                    pass
        except Exception as exc:  # noqa: BLE001
            logger.warning("MQTT-Discovery fehlgeschlagen: %s", exc)
        return list(found.values())

    # Best-effort-Mapping HA-artiger domain/service-Paare auf
    # Zigbee2MQTT-uebliche Set-Payloads. Andere MQTT-Konventionen
    # (nicht Zigbee2MQTT) muessten hier ergaenzt werden - bewusst klein
    # gehalten statt spekulativ auf alle denkbaren Setups zu raten.
    _SERVICE_PAYLOADS = {
        ("light", "turn_on"): {"state": "ON"},
        ("light", "turn_off"): {"state": "OFF"},
        ("lock", "unlock"): {"state": "UNLOCK"},
        ("lock", "lock"): {"state": "LOCK"},
    }

    async def call_service(self, domain: str, service: str, entity_id: str, **kwargs) -> None:
        """Publiziert auf '<entity_id>/set' (Zigbee2MQTT-Konvention:
        entity_id ist hier das Basis-Topic des Geraets, wie bei der
        Sensor-Zuordnung hinterlegt)."""
        payload = self._SERVICE_PAYLOADS.get((domain, service), kwargs or {"state": "ON"})
        topic = f"{entity_id}/set"
        async with aiomqtt.Client(
            hostname=self.host, port=self.port,
            username=self.username, password=self.password,
        ) as client:
            await client.publish(topic, payload=json.dumps(payload))

    async def listen(self, on_event: EventCallback) -> None:
        backoff = 2
        while not self._stop:
            try:
                await self._listen_once(on_event)
                backoff = 2
            except Exception as exc:  # noqa: BLE001
                if self._stop:
                    return
                logger.warning(
                    "MQTT-Verbindung verloren (%s), erneuter Versuch in %ss", exc, backoff
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)

    async def _listen_once(self, on_event: EventCallback) -> None:
        async with aiomqtt.Client(
            hostname=self.host, port=self.port,
            username=self.username, password=self.password,
        ) as client:
            await client.subscribe(f"{self.topic_prefix}/#")
            logger.info("MQTT verbunden, abonniert: %s/#", self.topic_prefix)

            async for message in client.messages:
                if self._stop:
                    return
                topic = str(message.topic)
                if topic.endswith("/bridge/devices") or "/bridge/" in topic:
                    continue

                state = self._extract_state(message.payload)
                if state is None:
                    continue

                # Lokale Systemzeit, konsistent mit dem HA-Adapter (siehe
                # dortiger Kommentar) - Container-Zeitzone wird vom
                # Install-Script gesetzt.
                await on_event(
                    SensorEvent(
                        external_id=topic,
                        state=state,
                        occurred_at=datetime.now(),
                    )
                )

    @staticmethod
    def _extract_state(payload: bytes) -> Optional[str]:
        try:
            data = json.loads(payload)
        except (json.JSONDecodeError, UnicodeDecodeError):
            # Manche Geraete senden reinen Text statt JSON (z.B. "ON"/"OFF")
            try:
                return payload.decode().strip()
            except UnicodeDecodeError:
                return None

        for key in STATE_KEYS:
            if key in data:
                return str(data[key])
        return None
