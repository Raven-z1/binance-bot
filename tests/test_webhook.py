import asyncio
import hashlib
import hmac
import json
from typing import Any

import httpx

from app.main import app


def _sign(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


async def _post_signed(
    client: httpx.AsyncClient, payload: dict[str, Any], secret: str = "test_secret"
) -> httpx.Response:
    raw = json.dumps(payload).encode()
    resp = await client.post(
        "/webhook",
        content=raw,
        headers={"X-Hub-Signature-256": _sign(raw, secret)},
    )
    if app.state.background_tasks:
        await asyncio.gather(*list(app.state.background_tasks))
    return resp


def test_webhook_verification_and_health(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("DB_PATH", str(tmp_path / "bot.db"))
    monkeypatch.setenv("VERIFY_TOKEN", "my_verify_tok")
    monkeypatch.setenv("META_APP_SECRET", "test_secret")

    async def run() -> None:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                health = await client.get("/health")
                assert health.status_code == 200
                assert health.json() == {"status": "ok"}

                ok = await client.get(
                    "/webhook",
                    params={
                        "hub.mode": "subscribe",
                        "hub.verify_token": "my_verify_tok",
                        "hub.challenge": "123456",
                    },
                )
                assert ok.status_code == 200
                assert ok.text == "123456"

                bad = await client.get(
                    "/webhook",
                    params={
                        "hub.mode": "subscribe",
                        "hub.verify_token": "wrong",
                        "hub.challenge": "123456",
                    },
                )
                assert bad.status_code == 403

    asyncio.run(run())


def test_rejects_tampered_signature(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("DB_PATH", str(tmp_path / "bot.db"))
    monkeypatch.setenv("META_APP_SECRET", "real_secret")

    async def run() -> None:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                raw = json.dumps({"object": "page", "entry": []}).encode()
                resp = await client.post(
                    "/webhook",
                    content=raw,
                    headers={"X-Hub-Signature-256": _sign(raw, "wrong_secret")},
                )
                assert resp.status_code == 403

                missing = await client.post("/webhook", content=raw)
                assert missing.status_code == 403

    asyncio.run(run())


def test_dedup_echo_and_sticker_attachments(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("DB_PATH", str(tmp_path / "bot.db"))
    monkeypatch.setenv("META_APP_SECRET", "test_secret")
    monkeypatch.setenv("PAGE_ACCESS_TOKEN", "page_tok")

    async def run() -> None:
        meta_calls: list[dict[str, Any]] = []
        gemini_calls = 0

        def mock_handler(request: httpx.Request) -> httpx.Response:
            nonlocal gemini_calls
            if "generativelanguage.googleapis.com" in str(request.url):
                gemini_calls += 1
                raise AssertionError("Gemini must not be called for echo/dedup/sticker")
            meta_calls.append(json.loads(request.content))
            return httpx.Response(200, json={"message_id": "ok"})

        async with app.router.lifespan_context(app):
            mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler))
            app.state.meta_client._client = mock_client
            app.state.ai_agent._client = mock_client
            app.state.notifier._client = mock_client
            app.state.kb_loader._client = mock_client

            try:
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    # 1. Echo message must be ignored
                    echo_payload = {
                        "object": "page",
                        "entry": [
                            {
                                "id": "page_1",
                                "messaging": [
                                    {
                                        "sender": {"id": "user_1"},
                                        "recipient": {"id": "page_1"},
                                        "message": {"mid": "mid_echo_1", "text": "hello", "is_echo": True},
                                    }
                                ],
                            }
                        ],
                    }
                    assert (await _post_signed(client, echo_payload)).status_code == 200
                    assert len(meta_calls) == 0

                    # 2. Sticker-only attachment triggers canned menu once, duplicate mid dropped
                    sticker_payload = {
                        "object": "page",
                        "entry": [
                            {
                                "id": "page_1",
                                "messaging": [
                                    {
                                        "sender": {"id": "user_1"},
                                        "recipient": {"id": "page_1"},
                                        "message": {
                                            "mid": "mid_sticker_1",
                                            "attachments": [{"type": "sticker", "payload": {"url": "https://cdn.fb/s.png"}}],
                                        },
                                    }
                                ],
                            }
                        ],
                    }
                    assert (await _post_signed(client, sticker_payload)).status_code == 200
                    assert (await _post_signed(client, sticker_payload)).status_code == 200
                    assert len(meta_calls) == 1
                    assert meta_calls[0]["recipient"] == {"id": "user_1"}
                    assert len(meta_calls[0]["message"]["quick_replies"]) == 5

                    # 3. Image-only attachment handled cleanly without Gemini
                    image_payload = {
                        "object": "page",
                        "entry": [
                            {
                                "id": "page_1",
                                "messaging": [
                                    {
                                        "sender": {"id": "user_2"},
                                        "recipient": {"id": "page_1"},
                                        "message": {
                                            "mid": "mid_img_1",
                                            "attachments": [{"type": "image", "payload": {"url": "https://cdn.fb/i.jpg"}}],
                                        },
                                    }
                                ],
                            }
                        ],
                    }
                    assert (await _post_signed(client, image_payload)).status_code == 200
                    assert len(meta_calls) == 2
                    assert gemini_calls == 0
            finally:
                await mock_client.aclose()

    asyncio.run(run())
