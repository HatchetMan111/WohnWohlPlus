import logging
from abc import ABC, abstractmethod

import httpx

from app.core.config import Settings

logger = logging.getLogger("wohnwohlplus.notifier")


class Notifier(ABC):
    @abstractmethod
    async def send(self, message: str) -> None:
        ...

    async def send_to(self, target: str, message: str) -> None:
        """Gezielt an EINEN Empfaenger senden (fuer die Eskalationskette,
        die Notfallkontakte einzeln nacheinander benachrichtigt statt an
        alle konfigurierten Kanaele zu broadcasten). Default-Implementierung
        faellt auf den Broadcast zurueck, falls ein Notifier kein gezieltes
        Senden unterstuetzt (z.B. NullNotifier)."""
        await self.send(message)


class TelegramNotifier(Notifier):
    """MVP-Benachrichtigungskanal. Nutzung: Telegram-Bot ueber @BotFather
    anlegen, Token in WWP_TELEGRAM_TOKEN eintragen, die eigene
    Chat-ID (oder mehrere, kommagetrennt) in WWP_TELEGRAM_CHAT_IDS.
    Weitere Kanaele (ntfy, E-Mail) koennen als zusaetzliche Notifier-
    Implementierungen ergaenzt und in main.py per MultiNotifier
    kombiniert werden."""

    API_BASE = "https://api.telegram.org"

    def __init__(self, bot_token: str, chat_ids: list[str]):
        self.bot_token = bot_token
        self.chat_ids = chat_ids

    async def send(self, message: str) -> None:
        if not self.chat_ids:
            logger.warning("Kein Telegram-Chat konfiguriert, Nachricht wird verworfen: %s", message)
            return

        async with httpx.AsyncClient(timeout=10) as client:
            for chat_id in self.chat_ids:
                resp = await client.post(
                    f"{self.API_BASE}/bot{self.bot_token}/sendMessage",
                    json={"chat_id": chat_id, "text": message},
                )
                if resp.status_code != 200:
                    logger.error(
                        "Telegram-Versand an %s fehlgeschlagen (HTTP %s): %s",
                        chat_id, resp.status_code, resp.text[:300],
                    )
                    resp.raise_for_status()

    async def send_to(self, target: str, message: str) -> None:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(
                f"{self.API_BASE}/bot{self.bot_token}/sendMessage",
                json={"chat_id": target, "text": message},
            )
            if resp.status_code != 200:
                logger.error(
                    "Telegram-Versand an %s fehlgeschlagen (HTTP %s): %s",
                    target, resp.status_code, resp.text[:300],
                )
                resp.raise_for_status()


class NullNotifier(Notifier):
    """Fallback wenn kein Kanal konfiguriert ist - loggt statt zu senden,
    damit die App auch ohne Telegram-Setup startet und getestet werden kann."""

    async def send(self, message: str) -> None:
        logger.info("[Notifier deaktiviert] %s", message)


def build_notifier(settings: Settings) -> Notifier:
    if settings.telegram_bot_token and settings.telegram_chat_id_list():
        return TelegramNotifier(settings.telegram_bot_token, settings.telegram_chat_id_list())
    logger.warning(
        "Keine Benachrichtigung konfiguriert (WWP_TELEGRAM_TOKEN/WWP_TELEGRAM_CHAT_IDS "
        "fehlen) - Alerts werden nur geloggt und im Dashboard angezeigt."
    )
    return NullNotifier()
