from typing import Optional

from sqlmodel import SQLModel, Field


class BaselineBucket(SQLModel, table=True):
    """Gelerntes Bewegungsprofil: fuer jede Person, jeden Stundenslot (0-23)
    und Werktag/Wochenende getrennt, wie oft in diesem Slot ueber die
    letzten N Tage Aktivitaet beobachtet wurde. day_type ist 'weekday'
    oder 'weekend' - bewusst grob, damit auch mit wenigen Wochen Daten
    schon eine stabile Statistik entsteht."""

    id: Optional[int] = Field(default=None, primary_key=True)
    person_id: int = Field(foreign_key="person.id", index=True)
    day_type: str  # "weekday" | "weekend"
    hour: int  # 0-23

    observed_days: int = Field(default=0)   # Anzahl Tage, an denen dieser Slot ausgewertet wurde
    active_days: int = Field(default=0)     # Anzahl Tage, an denen Aktivitaet erkannt wurde

    @property
    def activity_probability(self) -> float:
        if self.observed_days == 0:
            return 0.0
        return self.active_days / self.observed_days
