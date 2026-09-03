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

    # --- Sturzerkennung & Notruf-Eskalationskette (Feature 2) ---
    # Bewusst per Person UND per Schalter deaktivierbar/deaktiviert per
    # Default: bevor jemand eine Tuer aus der Ferne entriegeln laesst,
    # muss das explizit eingerichtet werden.
    escalation_enabled: bool = Field(default=False)

    # Kommagetrennte HA-entity_ids fuer Lichter, die bei Sturzerkennung
    # sofort eingeschaltet werden (leer = ueberspringen).
    fall_light_entities: str = Field(default="")

    # Optionale Durchsage: HA-Service im Format "domain.service"
    # (z.B. "tts.cloud_say") + Ziel-Entity (z.B. media_player.flur) +
    # Text. Leer = ueberspringen - je nach HA-TTS-Setup unterschiedlich
    # konfiguriert, daher bewusst generisch statt fest verdrahtet.
    fall_announcement_service: str = Field(default="")
    fall_announcement_target: str = Field(default="")
    fall_announcement_message: str = Field(
        default="Achtung, ein moeglicher Sturz wurde erkannt. Bitte pruefen."
    )

    # HA-entity_id des Smart Locks, das NUR entriegelt wird, wenn ALLE
    # Notfallkontakte nacheinander nicht bestaetigt haben. Leer = niemals
    # automatisch entriegeln (sicherer Default).
    fall_lock_entity: str = Field(default="")

    # Wie lange (Minuten) ein Kontakt Zeit hat zu bestaetigen, bevor zum
    # naechsten eskaliert wird.
    fall_stage_timeout_minutes: int = Field(default=5)
