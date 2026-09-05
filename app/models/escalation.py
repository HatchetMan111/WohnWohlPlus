import enum
from datetime import datetime
from typing import Optional

from sqlmodel import SQLModel, Field


class EmergencyContact(SQLModel, table=True):
    """Ein Notfallkontakt in der 'Anrufliste' - wird der Reihe nach
    (aufsteigend nach priority) benachrichtigt, bis jemand bestaetigt oder
    die Liste erschoepft ist."""

    id: Optional[int] = Field(default=None, primary_key=True)
    person_id: int = Field(foreign_key="person.id", index=True)
    name: str
    telegram_chat_id: str
    priority: int = Field(default=0)  # niedriger = wird zuerst kontaktiert
    enabled: bool = Field(default=True)


class EscalationStatus(str, enum.Enum):
    ACTIVE = "active"            # Eskalation laeuft, wartet auf Bestaetigung
    CONFIRMED = "confirmed"      # jemand hat bestaetigt, sich zu kuemmern
    CANCELLED = "cancelled"      # als Fehlalarm abgebrochen
    LOCK_OPENED = "lock_opened"  # alle Kontakte erschoepft, Tuer entriegelt
    EXHAUSTED = "exhausted"      # alle Kontakte erschoepft, KEIN Lock konfiguriert


class EscalationEvent(SQLModel, table=True):
    """Eine aktive (oder abgeschlossene) Sturz-Eskalation. confirm_token ist
    das 'Passwort' fuer die oeffentlichen (nicht eingeloggten)
    Bestaetigen-/Abbrechen-Links, die per Telegram verschickt werden -
    Sicherheit ueber Unratbarkeit des Tokens statt ueber Login, damit
    Angehoerige direkt aus der Telegram-Nachricht heraus reagieren
    koennen, auch ohne im Dashboard eingeloggt zu sein."""

    id: Optional[int] = Field(default=None, primary_key=True)
    person_id: int = Field(foreign_key="person.id", index=True)
    device_id: int = Field(foreign_key="device.id")

    status: EscalationStatus = Field(default=EscalationStatus.ACTIVE)
    confirm_token: str = Field(index=True)

    # Index in die (nach priority sortierte) Kontaktliste - welcher
    # Kontakt aktuell benachrichtigt ist / als naechstes dran waere.
    current_contact_index: int = Field(default=0)
    # Wann die aktuelle Eskalationsstufe ohne Reaktion ablaeuft und zum
    # naechsten Kontakt (bzw. zum Entriegeln) uebergegangen wird.
    next_check_at: Optional[datetime] = Field(default=None)

    created_at: datetime = Field(default_factory=datetime.now)
    resolved_at: Optional[datetime] = Field(default=None)
    resolved_by: Optional[str] = Field(default=None)

    # Manuell ausgeloester Test-Alarm (Einstellungen -> "Test-Alarm
    # ausloesen") statt echter Sturzerkennung - Nachrichten werden
    # deutlich als Test gekennzeichnet, und die finale Tuer-Entriegelung
    # wird bei einem Test NIE wirklich ausgefuehrt (siehe
    # escalation_engine.py::_exhaust_escalation).
    is_test: bool = Field(default=False)


class EscalationLogEntry(SQLModel, table=True):
    """Audit-Trail fuer eine Eskalation - jede Aktion (Licht an, Kontakt X
    benachrichtigt, bestaetigt, Tuer entriegelt, ...) wird protokolliert.
    Wichtig fuer Vertrauen der Angehoerigen: nachvollziehbar, was das
    System wann getan hat."""

    id: Optional[int] = Field(default=None, primary_key=True)
    event_id: int = Field(foreign_key="escalationevent.id", index=True)
    occurred_at: datetime = Field(default_factory=datetime.now)
    message: str
