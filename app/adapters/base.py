from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import Awaitable, Callable, Optional


@dataclass
class SensorEvent:
    """Normalisiertes Event, unabhaengig davon ob es von Home Assistant
    oder direkt per MQTT kam. Die Routine Engine kennt nur diese Form."""

    external_id: str  # HA entity_id oder MQTT-Topic
    state: str
    occurred_at: datetime


@dataclass
class DiscoveredEntity:
    """Ein vom Backend gefundenes, noch nicht zugeordnetes Geraet - fuer
    die Einrichtungs-UI, in der man Sensoren einer Person/Raum zuweist."""

    external_id: str
    friendly_name: str
    domain: str  # z.B. "binary_sensor", oder bei MQTT der Topic-Praefix


EventCallback = Callable[[SensorEvent], Awaitable[None]]


def is_active_state(state: str) -> bool:
    """Ob ein State-String als 'aktiv/ausgeloest' zu werten ist (z.B.
    Bewegung erkannt, Tuer offen) - gemeinsam genutzt von RoutineEngine
    und CareOsRuntime, damit es nur eine Quelle der Wahrheit dafuer gibt."""
    return state.lower() in {"on", "open", "detected", "true", "1", "occupied"}


class SensorBackend(ABC):
    """Gemeinsames Interface fuer alle Sensor-Quellen. Die Engines
    arbeiten ausschliesslich gegen dieses Interface, nie gegen HA- oder
    MQTT-spezifischen Code - dadurch bleibt 'mit HA oder standalone'
    tatsaechlich austauschbar statt zwei getrennte Codepfade."""

    name: str = "base"

    @abstractmethod
    async def connect(self) -> None:
        """Verbindung aufbauen. Muss bei Fehlschlag eine Exception werfen,
        nicht still fehlschlagen - der Aufrufer kuemmert sich um Retry/Log."""

    @abstractmethod
    async def disconnect(self) -> None:
        ...

    @abstractmethod
    async def listen(self, on_event: EventCallback) -> None:
        """Blockierend (in eigenem Task laufend): ruft on_event() fuer
        jedes eingehende, relevante Sensor-Event auf."""

    @abstractmethod
    async def discover_entities(self, domains: Optional[set[str]] = None) -> list[DiscoveredEntity]:
        """Liste verfuegbarer Sensoren/Geraete fuer die Einrichtungs-UI.
        domains schraenkt bei HA optional auf bestimmte Domains ein (z.B.
        {'light'} fuer den Eskalations-Konfig-Picker statt der
        sensor-typischen Domains) - MQTT-Backends ignorieren den
        Parameter, da Zigbee2MQTT-Topics nicht nach HA-Domain
        kategorisiert sind."""

    async def call_service(self, domain: str, service: str, entity_id: str, **kwargs) -> None:
        """Aktive Aktion ausloesen (Licht an, Tuer entriegeln, Durchsage
        etc.) - fuer die Notruf-Eskalationskette (Feature 2). domain/
        service folgen der Home-Assistant-Konvention (z.B. domain='light',
        service='turn_on'), MQTT-Backends bilden das intern passend ab.
        Muss bei Fehlschlag eine Exception werfen, damit die Escalation
        Engine den Fehler protokollieren kann - NICHT still schlucken."""
        raise NotImplementedError(
            f"{self.name}-Backend unterstuetzt aktuell keine call_service()-Aktionen"
        )
