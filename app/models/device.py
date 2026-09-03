import enum
from datetime import datetime
from typing import Optional

from sqlmodel import SQLModel, Field


class DeviceKind(str, enum.Enum):
    MOTION = "motion"           # PIR/mmWave Bewegungsmelder, generischer Raum
    BATHROOM_MOTION = "bathroom_motion"  # Bewegungsmelder speziell im Bad/WC
    DOOR = "door"                # Tuer-/Fensterkontakt
    BED = "bed"                  # Bett-Sensor (Anwesenheit im Bett)
    FALL_DETECTION = "fall_detection"  # mmWave-Sturzerkennung (z.B. Aqara FP2)
    OTHER = "other"


class BackendType(str, enum.Enum):
    HOME_ASSISTANT = "home_assistant"
    MQTT = "mqtt"


class Device(SQLModel, table=True):
    """Ein einzelner Sensor. external_id ist je nach backend entweder eine
    HA entity_id (z.B. 'binary_sensor.flur_bewegung') oder ein MQTT-Topic
    (z.B. 'zigbee2mqtt/bad_pir')."""

    id: Optional[int] = Field(default=None, primary_key=True)
    person_id: Optional[int] = Field(default=None, foreign_key="person.id")

    name: str
    room: str
    kind: DeviceKind = Field(default=DeviceKind.MOTION)
    backend: BackendType = Field(default=BackendType.HOME_ASSISTANT)
    external_id: str

    enabled: bool = Field(default=True)

    # Wird bei jedem empfangenen Event aktualisiert, damit "Geraet seit X
    # nicht mehr gesehen" als eigener Alert-Typ moeglich ist.
    last_seen_at: Optional[str] = Field(default=None)

    # Fuer die Offline-Erkennung: ein frisch angelegtes Geraet soll nicht
    # sofort als "offline" gemeldet werden, bevor es ueberhaupt Zeit hatte,
    # sich einmal zu melden - dafuer wird created_at gegen die
    # Offline-Schwelle geprueft, wenn last_seen_at noch leer ist.
    created_at: str = Field(default_factory=lambda: datetime.now().isoformat())

