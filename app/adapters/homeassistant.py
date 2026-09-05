import asyncio
import json
import logging
from datetime import datetime
from typing import Optional

import aiohttp

from app.adapters.base import DiscoveredEntity, EventCallback, SensorBackend, SensorEvent

logger = logging.getLogger("wohnwohlplus.adapters.ha")

# Domains, die fuer die Bewegungs-/Praesenz-Auswertung relevant sind
# (Default fuer den Sensor-Picker im Einstellungen-Formular).
SENSOR_DOMAINS = {"binary_sensor", "device_tracker", "sensor"}
# Domains fuer die AKTIONEN der Eskalationskette (Licht/Lock/Durchsage-
# Ziel) - separater Picker im Eskalations-Konfig-Formular.
ACTION_DOMAINS = {"light", "lock", "media_player"}


class HomeAssistantBackend(SensorBackend):
    name = "home_assistant"

    def __init__(self, base_url: str, token: str):
        # base_url z.B. "http://homeassistant.local:8123" (ohne trailing slash)
        self.base_url = base_url.rstrip("/")
        self.token = token
        self._session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._stop = False

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}

    async def connect(self) -> None:
        self._session = aiohttp.ClientSession(headers=self._headers())
        try:
            # Schneller Fail-Fast-Check, bevor der Listener-Loop gestartet wird.
            async with self._session.get(f"{self.base_url}/api/") as resp:
                if resp.status != 200:
                    text = await resp.text()
                    raise ConnectionError(
                        f"Home Assistant API nicht erreichbar (HTTP {resp.status}): {text[:200]}"
                    )
        except Exception:
            # Bei JEDEM Fehler hier (Timeout, DNS, HTTP-Status...) die schon
            # erstellte Session wieder schliessen, sonst bleibt sie offen -
            # der Aufrufer bekommt die Exception und ruft disconnect() bei
            # einem gescheiterten connect() typischerweise nicht auf.
            await self._session.close()
            self._session = None
            raise
        logger.info("Verbindung zu Home Assistant unter %s hergestellt", self.base_url)

    async def disconnect(self) -> None:
        self._stop = True
        if self._ws is not None and not self._ws.closed:
            await self._ws.close()
        if self._session is not None and not self._session.closed:
            await self._session.close()

    async def discover_entities(self, domains: Optional[set[str]] = None) -> list[DiscoveredEntity]:
        assert self._session is not None, "connect() muss vor discover_entities() aufgerufen werden"
        allowed = domains or SENSOR_DOMAINS
        async with self._session.get(f"{self.base_url}/api/states") as resp:
            resp.raise_for_status()
            states = await resp.json()

        entities = []
        for s in states:
            entity_id = s.get("entity_id", "")
            domain = entity_id.split(".", 1)[0] if "." in entity_id else ""
            if domain not in allowed:
                continue
            friendly = s.get("attributes", {}).get("friendly_name", entity_id)
            entities.append(DiscoveredEntity(external_id=entity_id, friendly_name=friendly, domain=domain))
        return entities

    async def call_service(self, domain: str, service: str, entity_id: str, **kwargs) -> None:
        """Ruft HA's REST-Service-Endpoint auf (POST /api/services/<domain>/
        <service>). Nutzt bewusst eine EIGENE kurzlebige aiohttp-Session,
        falls diese Instanz nicht ueber connect() (Dauerverbindung der
        Runtime) laeuft, sondern ad-hoc fuer eine einzelne Aktion aus der
        Escalation Engine erstellt wurde."""
        own_session = self._session is None
        session = self._session or aiohttp.ClientSession(headers=self._headers())
        try:
            payload = {"entity_id": entity_id, **kwargs}
            async with session.post(
                f"{self.base_url}/api/services/{domain}/{service}", json=payload
            ) as resp:
                if resp.status not in (200, 201):
                    text = await resp.text()
                    raise RuntimeError(
                        f"HA-Service {domain}.{service} fuer {entity_id} fehlgeschlagen "
                        f"(HTTP {resp.status}): {text[:300]}"
                    )
        finally:
            if own_session:
                await session.close()

    async def listen(self, on_event: EventCallback) -> None:
        """Verbindet sich per WebSocket, authentifiziert sich und
        abonniert state_changed-Events. Reconnect mit Backoff bei
        Verbindungsabbruch, damit ein kurzer HA-Neustart nicht den
        gesamten WohnWohlPlus-Dienst zum Absturz bringt."""
        backoff = 2
        while not self._stop:
            try:
                await self._listen_once(on_event)
                backoff = 2  # nach erfolgreicher Session zuruecksetzen
            except Exception as exc:  # noqa: BLE001 - bewusst breit, wir loggen und retryen
                if self._stop:
                    return
                logger.warning(
                    "HA-WebSocket-Verbindung verloren (%s), erneuter Versuch in %ss", exc, backoff
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)

    async def _listen_once(self, on_event: EventCallback) -> None:
        assert self._session is not None
        ws_url = self.base_url.replace("http://", "ws://").replace("https://", "wss://")
        async with self._session.ws_connect(f"{ws_url}/api/websocket") as ws:
            self._ws = ws

            # HA-Auth-Handshake: auth_required -> auth -> auth_ok
            msg = await ws.receive_json()
            if msg.get("type") != "auth_required":
                raise ConnectionError(f"Unerwartete HA-WS-Antwort: {msg}")
            await ws.send_json({"type": "auth", "access_token": self.token})
            msg = await ws.receive_json()
            if msg.get("type") != "auth_ok":
                raise ConnectionError(f"HA-WebSocket-Authentifizierung fehlgeschlagen: {msg}")

            await ws.send_json({"id": 1, "type": "subscribe_events", "event_type": "state_changed"})
            ack = await ws.receive_json()
            if not ack.get("success", False):
                raise ConnectionError(f"Subscribe fehlgeschlagen: {ack}")

            logger.info("HA-WebSocket verbunden, Events werden empfangen")

            async for raw in ws:
                if self._stop:
                    return
                if raw.type != aiohttp.WSMsgType.TEXT:
                    continue
                data = json.loads(raw.data)
                if data.get("type") != "event":
                    continue
                event_data = data.get("event", {}).get("data", {})
                entity_id = event_data.get("entity_id")
                new_state = event_data.get("new_state")
                if not entity_id or new_state is None:
                    continue

                # Bewusst lokale Systemzeit (nicht UTC): die Baseline- und
                # Check-Logik rechnet in lokalen Wanduhrzeiten (z.B.
                # "7 Uhr aufstehen"). Der Container muss daher auf die
                # Zeitzone des Haushalts gesetzt sein (macht das Install-
                # Script automatisch, siehe install/wohnwohlplus-install.sh).
                await on_event(
                    SensorEvent(
                        external_id=entity_id,
                        state=str(new_state.get("state")),
                        occurred_at=datetime.now(),
                    )
                )
