import asyncio
import hashlib
import hmac
import json
import logging
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from app import rule_engine
from app.ai_agent import GeminiAgent
from app.config import Settings
from app.db import Database
from app.kb_loader import KBLoader
from app.meta_client import MetaClient
from app.notifier import TelegramNotifier

logger = logging.getLogger(__name__)


def _verify_signature(raw_body: bytes, signature: str, app_secret: str) -> bool:
    if not app_secret or not signature.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(
        app_secret.encode("utf-8"), raw_body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(signature, expected)


async def _handle_feed_change(
    change: dict[str, Any], page_id: str, state: Any
) -> None:
    if change.get("field") != "feed":
        return
    value = change.get("value") or {}
    if value.get("item") != "comment" or value.get("verb") != "add":
        return

    sender_id = str((value.get("from") or {}).get("id", ""))
    if page_id and sender_id == page_id:
        return

    comment_id = str(value.get("comment_id") or "")
    if not comment_id:
        return
    if not await state.db.mark_processed_if_new(comment_id):
        return

    match = rule_engine.match_comment(str(value.get("message") or ""))
    if match is None:
        return

    await state.meta_client.reply_to_comment(comment_id, match.public_text)
    await state.meta_client.send_private_reply(
        comment_id, match.private_text, quick_replies=match.quick_replies
    )


async def _handle_messaging_event(
    event: dict[str, Any], page_id: str, state: Any
) -> None:
    psid = str((event.get("sender") or {}).get("id", ""))
    if not psid:
        return

    # Listen for Meta Handover Protocol control changes before echo/human filtering.
    if "take_thread_control" in event:
        await state.db.set_human_controlled(psid, False)
        return
    if "pass_thread_control" in event:
        new_owner = str(
            (event["pass_thread_control"] or {}).get("new_owner_app_id", "")
        )
        if new_owner == str(state.settings.PAGE_INBOX_APP_ID):
            await state.db.set_human_controlled(psid, True, reason="manual_handover")
        else:
            await state.db.set_human_controlled(psid, False)
        return

    message = event.get("message")
    postback = event.get("postback")
    if message and message.get("is_echo"):
        return
    if page_id and psid == page_id:
        return
    if not message and not postback:
        return

    if message and message.get("mid"):
        event_id = str(message["mid"])
    elif postback:
        event_id = str(
            postback.get("mid")
            or f"postback:{psid}:{event.get('timestamp', '')}:{postback.get('payload', '')}"
        )
    else:
        event_id = f"msg:{psid}:{event.get('timestamp', '')}"

    if not await state.db.mark_processed_if_new(event_id):
        return

    if await state.db.is_human_controlled(psid):
        return

    text = str((message or {}).get("text") or "").strip()
    quick_reply = (message or {}).get("quick_reply")
    has_attachment = bool(
        (message or {}).get("attachments") or (message or {}).get("sticker_id")
    )

    if message and not quick_reply and not text and has_attachment:
        await state.meta_client.send_quick_replies(
            psid, rule_engine.NON_TEXT_REPLY, rule_engine.MENU_QUICK_REPLIES
        )
        return

    payload_key = (
        quick_reply.get("payload")
        if isinstance(quick_reply, dict)
        else (postback.get("payload") if isinstance(postback, dict) else None)
    )
    if payload_key:
        rule_res = rule_engine.handle_payload(str(payload_key))
        if rule_res is not None:
            if rule_res.quick_replies:
                await state.meta_client.send_quick_replies(
                    psid, rule_res.text, rule_res.quick_replies
                )
            else:
                await state.meta_client.send_text(psid, rule_res.text)
            if rule_res.trigger_handover:
                await state.meta_client.pass_thread_control(
                    psid, metadata="MENU_HUMAN"
                )
                await state.db.set_human_controlled(
                    psid, True, reason="human_requested"
                )
                await state.notifier.notify_handover(
                    psid, "human_requested", text or str(payload_key)
                )
            return
        if not text:
            return

    if not text:
        return

    history = await state.db.get_recent_history(psid, limit=8)
    kb_text = await state.kb_loader.get_kb_text()
    result = await state.ai_agent.generate_reply(
        user_message=text, history=history, kb_text=kb_text
    )

    await state.meta_client.send_text(psid, result.reply)

    if result.extracted_lead.phone:
        lead = result.extracted_lead
        await state.db.upsert_lead(
            psid=psid,
            name=lead.name,
            phone=lead.phone,
            goal=lead.goal,
            preferred_time=lead.preferred_time,
            raw_message=text,
        )
        await state.notifier.notify_lead(
            psid=psid,
            name=lead.name,
            phone=lead.phone,
            goal=lead.goal,
            preferred_time=lead.preferred_time,
            raw_message=text,
        )

    if result.needs_handover:
        await state.meta_client.pass_thread_control(
            psid, metadata=result.handover_reason
        )
        await state.db.set_human_controlled(
            psid, True, reason=result.handover_reason
        )
        await state.notifier.notify_handover(psid, result.handover_reason, text)

    await state.db.add_message(psid, "user", text)
    await state.db.add_message(psid, "model", result.reply)
    await state.db.maybe_prune_old_data(days=30)


async def process_webhook_payload(payload: dict[str, Any], state: Any) -> None:
    if payload.get("object") != "page":
        return
    for entry in payload.get("entry") or []:
        page_id = str(entry.get("id") or "")
        for change in entry.get("changes") or []:
            try:
                await _handle_feed_change(change, page_id, state)
            except Exception:
                logger.exception("Error processing feed change")
        for event in entry.get("messaging") or []:
            try:
                await _handle_messaging_event(event, page_id, state)
            except Exception:
                logger.exception("Error processing messaging event")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings()
    db = Database(settings.DB_PATH)
    await db.init()
    http_client = httpx.AsyncClient(timeout=10.0)

    app.state.settings = settings
    app.state.db = db
    app.state.http_client = http_client
    app.state.meta_client = MetaClient(
        page_access_token=settings.PAGE_ACCESS_TOKEN,
        graph_version=settings.META_GRAPH_VERSION,
        page_inbox_app_id=settings.PAGE_INBOX_APP_ID,
        client=http_client,
    )
    app.state.kb_loader = KBLoader(
        json_path=settings.KB_JSON_PATH,
        csv_url=settings.KB_CSV_URL,
        client=http_client,
    )
    app.state.ai_agent = GeminiAgent(
        api_key=settings.GEMINI_API_KEY,
        model=settings.GEMINI_MODEL,
        client=http_client,
    )
    app.state.notifier = TelegramNotifier(
        bot_token=settings.TELEGRAM_BOT_TOKEN,
        chat_id=settings.TELEGRAM_CHAT_ID,
        client=http_client,
    )
    app.state.background_tasks = set()

    try:
        yield
    finally:
        pending = list(app.state.background_tasks)
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        await http_client.aclose()
        await db.close()


app = FastAPI(title="Gym FB Hybrid AI Agent", lifespan=lifespan)


@app.get("/health")
async def health(request: Request):
    try:
        await request.app.state.db.health_check()
        return {"status": "ok"}
    except Exception as exc:
        logger.error("Healthcheck failed: %s", exc)
        return JSONResponse(status_code=503, content={"status": "error"})


@app.get("/webhook")
async def verify_webhook(
    request: Request,
    hub_mode: str | None = Query(default=None, alias="hub.mode"),
    hub_verify_token: str | None = Query(default=None, alias="hub.verify_token"),
    hub_challenge: str | None = Query(default=None, alias="hub.challenge"),
):
    verify_token = request.app.state.settings.VERIFY_TOKEN
    if (
        hub_mode == "subscribe"
        and verify_token
        and hmac.compare_digest(hub_verify_token or "", verify_token)
    ):
        return PlainTextResponse(content=hub_challenge or "", status_code=200)
    raise HTTPException(status_code=403, detail="Invalid verification token")


@app.post("/webhook")
async def receive_webhook(request: Request):
    raw_body = await request.body()
    signature = request.headers.get("X-Hub-Signature-256", "")
    if not _verify_signature(
        raw_body, signature, request.app.state.settings.META_APP_SECRET
    ):
        raise HTTPException(status_code=403, detail="Invalid signature")

    try:
        payload = json.loads(raw_body)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON") from exc

    task = asyncio.create_task(process_webhook_payload(payload, request.app.state))
    request.app.state.background_tasks.add(task)
    task.add_done_callback(request.app.state.background_tasks.discard)
    return {"status": "ok"}
