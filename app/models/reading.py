from datetime import datetime
from typing import Optional

from sqlmodel import SQLModel, Field


class Reading(SQLModel, table=True):
    """Ein einzelnes Sensor-Event (z.B. Bewegung erkannt / Tuer geoeffnet).
    Bewusst schlank gehalten - die Baseline-Aggregation laeuft separat,
    damit diese Tabelle nicht unbegrenzt fuer Live-Auswertung durchsucht
    werden muss. Alte Readings koennen per Retention-Job geloescht werden,
    die aggregierten BaselineBuckets bleiben erhalten."""

    id: Optional[int] = Field(default=None, primary_key=True)
    device_id: int = Field(foreign_key="device.id", index=True)
    state: str  # z.B. "on"/"off", "open"/"closed"
    occurred_at: datetime = Field(index=True)
