import logging

import httpx

logger = logging.getLogger(__name__)


class TelegramNotifier:
    """Non-blocking Telegram alert sender for captured leads and human handovers."""

    def __init__(
        self,
        bot_token: str = "",
        chat_id: str = "",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.bot_token = bot_token.strip()
        self.chat_id = chat_id.strip()
        self._client = client

    async def send_alert(self, text: str) -> bool:
        if not self.bot_token or not self.chat_id:
            return False

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {"chat_id": self.chat_id, "text": text}
        try:
            if self._client is not None:
                resp = await self._client.post(url, json=payload, timeout=5.0)
            else:
                async with httpx.AsyncClient(timeout=5.0) as client:
                    resp = await client.post(url, json=payload)
            resp.raise_for_status()
            return True
        except Exception as exc:
            logger.warning("Telegram alert failed: %s", exc)
            return False

    async def notify_lead(
        self,
        psid: str,
        name: str | None,
        phone: str,
        goal: str | None,
        preferred_time: str | None,
        raw_message: str,
    ) -> bool:
        lines = [
            "New Gym Lead Captured",
            f"PSID: {psid}",
            f"Name: {name or 'N/A'}",
            f"Phone: {phone}",
            f"Goal: {goal or 'N/A'}",
            f"Preferred Time: {preferred_time or 'N/A'}",
            f"Message: {raw_message}",
        ]
        return await self.send_alert("\n".join(lines))

    async def notify_handover(
        self, psid: str, reason: str, last_message: str
    ) -> bool:
        lines = [
            "Human Handover Needed",
            f"PSID: {psid}",
            f"Reason: {reason}",
            f"Last Message: {last_message}",
        ]
        return await self.send_alert("\n".join(lines))
