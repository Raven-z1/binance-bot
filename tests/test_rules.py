import asyncio
import hashlib
import hmac
import json
from typing import Any

import httpx

from app import rule_engine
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


def test_quick_reply_titles_under_20_chars() -> None:
    assert len(rule_engine.MENU_QUICK_REPLIES) == 5
    for button in rule_engine.MENU_QUICK_REPLIES:
        assert button["content_type"] == "text"
        assert len(button["title"]) < 20, (
            f"Quick reply title {button['title']!r} is {len(button['title'])} chars"
        )


def test_comment_trigger_matching() -> None:
    assert rule_engine.match_comment("ဈေးဘယ်လောက်လဲ") is not None
    assert rule_engine.match_comment("စျေးနှုန်းသိချင်ပါတယ်") is not None
    assert rule_engine.match_comment("မန်ဘာကြေး info") is not None
    assert rule_engine.match_comment("PT price please") is not None
    assert rule_engine.match_comment("Free trial available?") is not None
    assert rule_engine.match_comment("Great concept, keep going!") is None


def test_quick_replies_and_feed_comments_bypass_gemini(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("DB_PATH", str(tmp_path / "bot.db"))
    monkeypatch.setenv("META_APP_SECRET", "test_secret")
    monkeypatch.setenv("PAGE_ACCESS_TOKEN", "page_tok")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tg_tok")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "tg_chat")

    async def run() -> None:
        meta_requests: list[tuple[str, dict[str, Any]]] = []
        tg_requests: list[dict[str, Any]] = []

        def mock_handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if "generativelanguage.googleapis.com" in url:
                raise AssertionError("Gemini must never be invoked for Layer 1 rules")
            body = json.loads(request.content)
            if "api.telegram.org" in url:
                tg_requests.append(body)
                return httpx.Response(200, json={"ok": True})
            meta_requests.append((url, body))
            return httpx.Response(200, json={"ok": True})

        async with app.router.lifespan_context(app):
            mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler))
            app.state.meta_client._client = mock_client
            app.state.ai_agent._client = mock_client
            app.state.notifier._client = mock_client
            app.state.kb_loader._client = mock_client

            try:
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    # 1. Quick reply MENU_PRICING
                    qr_payload = {
                        "object": "page",
                        "entry": [
                            {
                                "id": "page_1",
                                "messaging": [
                                    {
                                        "sender": {"id": "user_10"},
                                        "recipient": {"id": "page_1"},
                                        "message": {
                                            "mid": "mid_qr_1",
                                            "text": "Pricing (ဈေး)",
                                            "quick_reply": {"payload": "MENU_PRICING"},
                                        },
                                    }
                                ],
                            }
                        ],
                    }
                    assert (await _post_signed(client, qr_payload)).status_code == 200
                    assert len(meta_requests) == 1
                    assert "95,000 MMK" in meta_requests[0][1]["message"]["text"]

                    # 2. Feed comment trigger -> public reply + private reply; own page comment ignored
                    feed_payload = {
                        "object": "page",
                        "entry": [
                            {
                                "id": "page_1",
                                "changes": [
                                    {
                                        "field": "feed",
                                        "value": {
                                            "item": "comment",
                                            "verb": "add",
                                            "comment_id": "post1_comment1",
                                            "from": {"id": "user_99"},
                                            "message": "ဈေးဘယ်လောက်လဲ?",
                                        },
                                    },
                                    {
                                        "field": "feed",
                                        "value": {
                                            "item": "comment",
                                            "verb": "add",
                                            "comment_id": "post1_page_own",
                                            "from": {"id": "page_1"},
                                            "message": "Sent info via DM!",
                                        },
                                    },
                                ],
                            }
                        ],
                    }
                    assert (await _post_signed(client, feed_payload)).status_code == 200
                    assert len(meta_requests) == 3
                    assert "/v27.0/post1_comment1/comments" in meta_requests[1][0]
                    assert meta_requests[2][1]["recipient"] == {"comment_id": "post1_comment1"}

                    # 3. MENU_HUMAN postback -> handover + SQLite flag + Telegram alert
                    human_payload = {
                        "object": "page",
                        "entry": [
                            {
                                "id": "page_1",
                                "messaging": [
                                    {
                                        "sender": {"id": "user_10"},
                                        "recipient": {"id": "page_1"},
                                        "timestamp": 1700000000,
                                        "postback": {"payload": "MENU_HUMAN"},
                                    }
                                ],
                            }
                        ],
                    }
                    assert (await _post_signed(client, human_payload)).status_code == 200
                    assert any("/me/pass_thread_control" in u for u, _ in meta_requests)
                    assert await app.state.db.is_human_controlled("user_10") is True
                    assert len(tg_requests) == 1

                    # 4. Admin marks "Done" in Meta Business Suite -> pass_thread_control back to bot app
                    done_payload = {
                        "object": "page",
                        "entry": [
                            {
                                "id": "page_1",
                                "messaging": [
                                    {
                                        "sender": {"id": "user_10"},
                                        "recipient": {"id": "page_1"},
                                        "pass_thread_control": {"new_owner_app_id": "999888777"},
                                    }
                                ],
                            }
                        ],
                    }
                    assert (await _post_signed(client, done_payload)).status_code == 200
                    assert await app.state.db.is_human_controlled("user_10") is False
            finally:
                await mock_client.aclose()

    asyncio.run(run())
