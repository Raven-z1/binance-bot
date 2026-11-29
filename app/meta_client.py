import asyncio
import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)


class MetaClient:
    """Async Meta Graph API v27.0 client for Messenger DMs, Private Replies, and Handover."""

    def __init__(
        self,
        page_access_token: str,
        graph_version: str = "v27.0",
        page_inbox_app_id: str = "263902037430900",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.page_access_token = page_access_token
        self.graph_version = graph_version
        self.page_inbox_app_id = page_inbox_app_id
        self._client = client

    def _endpoint(self, path: str) -> str:
        return f"https://graph.facebook.com/{self.graph_version}/{path.lstrip('/')}"

    async def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.page_access_token:
            logger.warning("PAGE_ACCESS_TOKEN is not set; skipping Meta API POST to %s", path)
            return {}

        url = self._endpoint(path)
        headers = {"Authorization": f"Bearer {self.page_access_token}"}

        async def _send(client: httpx.AsyncClient) -> dict[str, Any]:
            for attempt in range(3):
                try:
                    resp = await client.post(url, json=payload, headers=headers)
                    if resp.status_code >= 500 and attempt < 2:
                        await asyncio.sleep(0.25 * (attempt + 1))
                        continue
                    resp.raise_for_status()
                    return resp.json() if resp.content else {}
                except httpx.TransportError:
                    if attempt == 2:
                        raise
                    await asyncio.sleep(0.25 * (attempt + 1))
            return {}

        if self._client is not None:
            return await _send(self._client)
        async with httpx.AsyncClient(timeout=10.0) as client:
            return await _send(client)

    async def send_text(self, psid: str, text: str) -> dict[str, Any]:
        return await self._post(
            "me/messages",
            {
                "recipient": {"id": psid},
                "messaging_type": "RESPONSE",
                "message": {"text": text},
            },
        )

    async def send_quick_replies(
        self, psid: str, text: str, quick_replies: list[dict[str, str]]
    ) -> dict[str, Any]:
        return await self._post(
            "me/messages",
            {
                "recipient": {"id": psid},
                "messaging_type": "RESPONSE",
                "message": {
                    "text": text,
                    "quick_replies": quick_replies,
                },
            },
        )

    async def send_private_reply(
        self,
        comment_id: str,
        text: str,
        quick_replies: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        message: dict[str, Any] = {"text": text}
        if quick_replies:
            message["quick_replies"] = quick_replies
        return await self._post(
            "me/messages",
            {
                "recipient": {"comment_id": comment_id},
                "message": message,
            },
        )

    async def reply_to_comment(self, comment_id: str, text: str) -> dict[str, Any]:
        return await self._post(
            f"{comment_id}/comments",
            {"message": text},
        )

    async def pass_thread_control(
        self, psid: str, metadata: str = "Handover to Page Inbox"
    ) -> dict[str, Any]:
        target_app_id: int | str = (
            int(self.page_inbox_app_id)
            if self.page_inbox_app_id.isdigit()
            else self.page_inbox_app_id
        )
        return await self._post(
            "me/pass_thread_control",
            {
                "recipient": {"id": psid},
                "target_app_id": target_app_id,
                "metadata": metadata,
            },
        )
