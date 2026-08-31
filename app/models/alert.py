import enum
from datetime import datetime
from typing import Optional

from sqlmodel import SQLModel, Field


class AlertType(str, enum.Enum):
    NO_MORNING_ACTIVITY = "no_morning_activity"
    NIGHT_BATHROOM_FREQUENCY = "night_bathroom_frequency"
    DEVICE_OFFLINE = "device_offline"
    GENERAL_INACTIVITY = "general_inactivity"


class AlertSeverity(str, enum.Enum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class Alert(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    person_id: int = Field(foreign_key="person.id", index=True)
    type: AlertType
    severity: AlertSeverity = Field(default=AlertSeverity.WARNING)

    # Nur bei device_id-spezifischen Alerts (aktuell: DEVICE_OFFLINE) gesetzt -
    # ermoeglicht Dedupe pro Geraet statt nur pro Person+Typ+Tag.
    device_id: Optional[int] = Field(default=None, foreign_key="device.id")

    # Klartext-Nachricht, bewusst nicht-diagnostisch formuliert (siehe
    # services/routine_engine.py) - das System stellt Vermutungen ueber
    # Aktivitaetsmuster an, keine medizinischen Diagnosen.
    message: str

    # Lokale Systemzeit, konsistent mit Reading.occurred_at (siehe dortiger
    # Kommentar in den Adaptern) - wichtig, damit "1x pro Tag"-Deduplizierung
    # in der Routine Engine mit denselben Tagesgrenzen rechnet.
    created_at: datetime = Field(default_factory=datetime.now, index=True)
    acknowledged_at: Optional[datetime] = Field(default=None)
    acknowledged_by: Optional[str] = Field(default=None)
    notified: bool = Field(default=False)
