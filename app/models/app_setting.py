from sqlmodel import SQLModel, Field


class AppSetting(SQLModel, table=True):
    """Generischer Key-Value-Speicher fuer Einstellungen, die zur Laufzeit
    per UI geaendert werden koennen sollen - im Unterschied zu den
    .env-Werten (WWP_*), die nur beim Start des Dienstes gelesen werden
    und eine Aenderung + systemctl restart erfordern wuerden. Aktuell nur
    fuer den Admin-Passwort-Hash genutzt, bewusst generisch fuer
    zukuenftige per-UI-aenderbare Einstellungen."""

    key: str = Field(primary_key=True)
    value: str
