from datetime import time
from typing import Optional

from sqlmodel import SQLModel, Field


class Person(SQLModel, table=True):
    """Eine betreute Person (z.B. 'Opa Karl'). Alle Geraete/Baselines/Alerts
    haengen an genau einer Person."""

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str
    timezone: str = Field(default="Europe/Berlin")

    # Erwartetes morgendliches Aufsteh-Fenster als grober Startwert.
    # Die Routine Engine lernt die tatsaechliche Baseline daraus fort,
    # dieser Wert dient nur als Kaltstart-Annahme bevor genug Daten da sind.
    expected_wake_time: time = Field(default=time(7, 0))
    wake_check_tolerance_minutes: int = Field(default=90)

    # Schwelle fuer die naechtliche Toiletten-Frequenz-Warnung:
    # Faktor gegenueber dem 7-Tage-Durchschnitt, ab dem gewarnt wird.
    night_bathroom_alert_factor: float = Field(default=2.0)
    night_bathroom_alert_min_count: int = Field(default=3)

    active: bool = Field(default=True)
