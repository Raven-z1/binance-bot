import asyncio
import hashlib
import hmac
import json
from typing import Any

import httpx

from app.kb_loader import KBLoader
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


def _dm_event(psid: str, mid: str, text: str) -> dict[str, Any]:
    return {
        "object": "page",
        "entry": [
            {
                "id": "page_1",
                "messaging": [
                    {
                        "sender": {"id": psid},
                        "recipient": {"id": "page_1"},
                        "message": {"mid": mid, "text": text},
                    }
                ],
            }
        ],
    }


def test_multiturn_lead_capture_and_telegram_alert(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("DB_PATH", str(tmp_path / "bot.db"))
    monkeypatch.setenv("META_APP_SECRET", "test_secret")
    monkeypatch.setenv("PAGE_ACCESS_TOKEN", "page_tok")
    monkeypatch.setenv("GEMINI_API_KEY", "gem_key")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tg_tok")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "tg_chat")

    async def run() -> None:
        gemini_requests: list[dict[str, Any]] = []
        tg_alerts: list[str] = []
        meta_replies: list[str] = []

        def mock_handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            body = json.loads(request.content)
            if "generativelanguage.googleapis.com" in url:
                gemini_requests.append(body)
                if len(gemini_requests) == 1:
                    structured = {
                        "reply": "မင်္ဂလာပါ Su Su! ဖုန်းနံပါတ်လေး ပေးခဲ့ပေးပါဦး။",
                        "needs_handover": False,
                        "handover_reason": "none",
                        "extracted_lead": {
                            "name": "Su Su",
                            "phone": None,
                            "goal": "weight loss",
                            "preferred_time": None,
                        },
                    }
                else:
                    structured = {
                        "reply": "ကျေးဇူးတင်ပါတယ် Su Su! Free Trial အတွက် Admin မှ ဆက်သွယ်ပေးပါမယ်။",
                        "needs_handover": False,
                        "handover_reason": "none",
                        "extracted_lead": {
                            "name": "Su Su",
                            "phone": "09777888999",
                            "goal": "weight loss",
                            "preferred_time": "evening",
                        },
                    }
                return httpx.Response(
                    200,
                    json={
                        "candidates": [
                            {"content": {"parts": [{"text": json.dumps(structured)}]}}
                        ]
                    },
                )
            if "api.telegram.org" in url:
                tg_alerts.append(body["text"])
                return httpx.Response(200, json={"ok": True})
            meta_replies.append(body["message"]["text"])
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
                    # Turn 1: name + goal, no phone yet
                    await _post_signed(client, _dm_event("psid_lead", "m1", "Hi I'm Su Su, want weight loss"))
                    assert await app.state.db.get_lead("psid_lead") is None
                    assert len(tg_alerts) == 0

                    # Turn 2: phone arrives -> history includes turn 1, complete lead saved + Telegram sent
                    await _post_signed(client, _dm_event("psid_lead", "m2", "09777888999 evening"))
                    assert len(gemini_requests[1]["contents"]) == 3  # turn1 user + turn1 model + turn2 user
                    lead = await app.state.db.get_lead("psid_lead")
                    assert lead is not None
                    assert lead["name"] == "Su Su"
                    assert lead["phone"] == "09777888999"
                    assert lead["goal"] == "weight loss"
                    assert lead["preferred_time"] == "evening"
                    assert len(tg_alerts) == 1
                    assert "09777888999" in tg_alerts[0]
                    assert len(meta_replies) == 2
            finally:
                await mock_client.aclose()

    asyncio.run(run())


def test_handover_ignores_user_until_take_thread_control(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("DB_PATH", str(tmp_path / "bot.db"))
    monkeypatch.setenv("META_APP_SECRET", "test_secret")
    monkeypatch.setenv("PAGE_ACCESS_TOKEN", "page_tok")
    monkeypatch.setenv("GEMINI_API_KEY", "gem_key")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tg_tok")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "tg_chat")

    async def run() -> None:
        gemini_calls = 0
        handover_calls: list[dict[str, Any]] = []
        tg_alerts: list[str] = []

        def mock_handler(request: httpx.Request) -> httpx.Response:
            nonlocal gemini_calls
            url = str(request.url)
            body = json.loads(request.content)
            if "generativelanguage.googleapis.com" in url:
                gemini_calls += 1
                structured = {
                    "reply": "For knee injuries, our admin team will assist you directly.",
                    "needs_handover": True,
                    "handover_reason": "medical",
                    "extracted_lead": {
                        "name": None,
                        "phone": None,
                        "goal": None,
                        "preferred_time": None,
                    },
                }
                return httpx.Response(
                    200,
                    json={
                        "candidates": [
                            {"content": {"parts": [{"text": json.dumps(structured)}]}}
                        ]
                    },
                )
            if "pass_thread_control" in url:
                handover_calls.append(body)
                return httpx.Response(200, json={"success": True})
            if "api.telegram.org" in url:
                tg_alerts.append(body["text"])
                return httpx.Response(200, json={"ok": True})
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
                    # 1. Medical question triggers handover
                    await _post_signed(client, _dm_event("psid_med", "m_med_1", "I have a knee injury, safe to squat?"))
                    assert gemini_calls == 1
                    assert len(handover_calls) == 1
                    assert handover_calls[0]["target_app_id"] == 263902037430900
                    assert await app.state.db.is_human_controlled("psid_med") is True
                    assert len(tg_alerts) == 1
                    assert "medical" in tg_alerts[0]

                    # 2. Subsequent message ignored while human controls thread
                    await _post_signed(client, _dm_event("psid_med", "m_med_2", "Hello? Anyone there?"))
                    assert gemini_calls == 1

                    # 3. take_thread_control webhook resets flag -> bot replies again
                    take_payload = {
                        "object": "page",
                        "entry": [
                            {
                                "id": "page_1",
                                "messaging": [
                                    {
                                        "sender": {"id": "psid_med"},
                                        "recipient": {"id": "page_1"},
                                        "take_thread_control": {"previous_owner_app_id": "263902037430900"},
                                    }
                                ],
                            }
                        ],
                    }
                    await _post_signed(client, take_payload)
                    assert await app.state.db.is_human_controlled("psid_med") is False

                    await _post_signed(client, _dm_event("psid_med", "m_med_3", "Thanks, what are your hours?"))
                    assert gemini_calls == 2
            finally:
                await mock_client.aclose()

    asyncio.run(run())


def test_gemini_error_fallback_and_kb_loader_cache(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("DB_PATH", str(tmp_path / "bot.db"))
    monkeypatch.setenv("META_APP_SECRET", "test_secret")
    monkeypatch.setenv("PAGE_ACCESS_TOKEN", "page_tok")
    monkeypatch.setenv("GEMINI_API_KEY", "gem_key")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tg_tok")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "tg_chat")

    async def run() -> None:
        csv_hits = 0

        def kb_handler(request: httpx.Request) -> httpx.Response:
            nonlocal csv_hits
            csv_hits += 1
            return httpx.Response(500, text="sheet unavailable")

        async with httpx.AsyncClient(transport=httpx.MockTransport(kb_handler)) as kb_client:
            loader = KBLoader(
                "data/gym_kb.json",
                csv_url="https://docs.google.com/spreadsheets/d/x/export?format=csv",
                client=kb_client,
            )
            kb1 = await loader.get_kb_text()
            kb2 = await loader.get_kb_text()
            assert "Iron Pulse Fitness Yangon" in kb1
            assert kb1 == kb2
            assert csv_hits == 1  # cached fallback for TTL

        sent_texts: list[str] = []
        handover_count = 0

        def api_fail_handler(request: httpx.Request) -> httpx.Response:
            nonlocal handover_count
            url = str(request.url)
            if "generativelanguage.googleapis.com" in url:
                return httpx.Response(503, text="unavailable")
            body = json.loads(request.content)
            if "pass_thread_control" in url:
                handover_count += 1
            elif "me/messages" in url:
                sent_texts.append(body["message"]["text"])
            return httpx.Response(200, json={"ok": True})

        async with app.router.lifespan_context(app):
            mock_client = httpx.AsyncClient(transport=httpx.MockTransport(api_fail_handler))
            app.state.meta_client._client = mock_client
            app.state.ai_agent._client = mock_client
            app.state.notifier._client = mock_client
            app.state.kb_loader._client = mock_client

            try:
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    await _post_signed(client, _dm_event("psid_err", "m_err_1", "Do you have sauna?"))
                    assert len(sent_texts) == 1
                    assert handover_count == 1
                    assert await app.state.db.is_human_controlled("psid_err") is True
            finally:
                await mock_client.aclose()

    asyncio.run(run())
