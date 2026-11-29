import json
import logging
from dataclasses import dataclass
from typing import Any

import httpx

logger = logging.getLogger(__name__)

VALID_HANDOVER_REASONS = {
    "human_requested",
    "complaint",
    "billing",
    "medical",
    "unknown_fact",
    "none",
}

SAFE_FALLBACK_REPLY = (
    "စိတ်မရှိပါနဲ့ခင်ဗျာ၊ အခုအချိန်မှာ System ခေတ္တအခက်အခဲရှိနေလို့ "
    "ကျွန်တော်တို့ Admin ကို ချိတ်ဆက်ပေးထားပါတယ်။ ခဏအတွင်း ပြန်လည်ဆက်သွယ်ပေးပါမယ်။\n\n"
    "I'm connecting you with our gym admin team so they can help you directly right away!"
)

RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "reply": {"type": "STRING"},
        "needs_handover": {"type": "BOOLEAN"},
        "handover_reason": {
            "type": "STRING",
            "enum": [
                "human_requested",
                "complaint",
                "billing",
                "medical",
                "unknown_fact",
                "none",
            ],
        },
        "extracted_lead": {
            "type": "OBJECT",
            "properties": {
                "name": {"type": "STRING", "nullable": True},
                "phone": {"type": "STRING", "nullable": True},
                "goal": {"type": "STRING", "nullable": True},
                "preferred_time": {"type": "STRING", "nullable": True},
            },
            "required": ["name", "phone", "goal", "preferred_time"],
        },
    },
    "required": ["reply", "needs_handover", "handover_reason", "extracted_lead"],
}


@dataclass
class ExtractedLead:
    name: str | None = None
    phone: str | None = None
    goal: str | None = None
    preferred_time: str | None = None


@dataclass
class AgentResult:
    reply: str
    needs_handover: bool
    handover_reason: str
    extracted_lead: ExtractedLead


def _build_system_prompt(kb_text: str) -> str:
    return (
        "You are the friendly front-desk assistant on Facebook Messenger for a gym business.\n"
        "LANGUAGE RULES:\n"
        "- Understand Burmese Unicode, Zawgyi-typed Burmese, English, and mixed Burmese-English.\n"
        "- Reply in the user's language (use clean Burmese Unicode when user writes Burmese/Zawgyi, "
        "English when user writes English, or natural mixed Burmese-English if they mix).\n"
        "- Keep `reply` concise: 2 to 4 clear sentences.\n\n"
        "STRICT GROUNDING & NO HALLUCINATION:\n"
        "- Use ONLY the Gym Knowledge Base below for prices, schedules, hours, locations, and policies.\n"
        "- NEVER invent prices, discounts, trainers, class times, or medical advice.\n"
        "- If the user asks for a gym fact not in the Knowledge Base, set `needs_handover` to true "
        "and `handover_reason` to \"unknown_fact\".\n\n"
        "MANDATORY HANDOVER TRIGGERS (set `needs_handover`: true):\n"
        "- User explicitly asks for a human/admin/staff -> \"human_requested\"\n"
        "- Complaints, dissatisfaction, disputes -> \"complaint\"\n"
        "- Billing, refunds, membership freeze/cancel, payment issues -> \"billing\"\n"
        "- Injuries, medical conditions, pregnancy, rehab, health advice -> \"medical\"\n"
        "- Missing KB fact -> \"unknown_fact\"\n"
        "- Otherwise set `needs_handover`: false and `handover_reason`: \"none\".\n\n"
        "LEAD EXTRACTION:\n"
        "- Extract `name`, `phone`, `goal`, and `preferred_time` across the entire conversation history "
        "plus the latest user message (for example, if name was shared earlier and phone is shared now, include both).\n"
        "- Use null for any field not yet provided.\n\n"
        f"GYM KNOWLEDGE BASE:\n{kb_text}"
    )


def _fallback_result(reason: str = "api_error") -> AgentResult:
    return AgentResult(
        reply=SAFE_FALLBACK_REPLY,
        needs_handover=True,
        handover_reason=reason,
        extracted_lead=ExtractedLead(),
    )


def _clean_opt_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


class GeminiAgent:
    """Layer 2 Gemini REST client returning structured JSON with strict handover guardrails."""

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-3.5-flash-lite",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.api_key = api_key.strip()
        self.model = model
        self._client = client

    def _endpoint(self) -> str:
        return f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"

    async def generate_reply(
        self,
        user_message: str,
        history: list[dict[str, str]],
        kb_text: str,
    ) -> AgentResult:
        if not self.api_key:
            logger.error("GEMINI_API_KEY is missing; triggering safe handover fallback")
            return _fallback_result("api_error")

        contents: list[dict[str, Any]] = [
            {"role": item["role"], "parts": [{"text": item["content"]}]}
            for item in history
            if item.get("role") in ("user", "model") and item.get("content")
        ]
        contents.append({"role": "user", "parts": [{"text": user_message}]})

        payload = {
            "systemInstruction": {"parts": [{"text": _build_system_prompt(kb_text)}]},
            "contents": contents,
            "generationConfig": {
                "temperature": 0.3,
                "responseMimeType": "application/json",
                "responseSchema": RESPONSE_SCHEMA,
            },
        }
        headers = {"x-goog-api-key": self.api_key}

        try:
            if self._client is not None:
                resp = await self._client.post(
                    self._endpoint(), json=payload, headers=headers, timeout=15.0
                )
            else:
                async with httpx.AsyncClient(timeout=15.0) as client:
                    resp = await client.post(
                        self._endpoint(), json=payload, headers=headers
                    )
            resp.raise_for_status()
            data = resp.json()
            raw_text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
            if raw_text.startswith("```"):
                raw_text = raw_text.strip("`").removeprefix("json").strip()
            parsed = json.loads(raw_text)
        except Exception as exc:
            logger.warning("Gemini generateContent failed; using safe fallback: %s", exc)
            return _fallback_result("api_error")

        reply = str(parsed.get("reply") or "").strip()
        if not reply:
            return _fallback_result("api_error")

        needs_handover = bool(parsed.get("needs_handover", False))
        reason = str(parsed.get("handover_reason") or "none")
        if reason not in VALID_HANDOVER_REASONS:
            reason = "unknown_fact" if needs_handover else "none"

        lead_raw = parsed.get("extracted_lead") or {}
        if not isinstance(lead_raw, dict):
            lead_raw = {}

        return AgentResult(
            reply=reply,
            needs_handover=needs_handover,
            handover_reason=reason,
            extracted_lead=ExtractedLead(
                name=_clean_opt_str(lead_raw.get("name")),
                phone=_clean_opt_str(lead_raw.get("phone")),
                goal=_clean_opt_str(lead_raw.get("goal")),
                preferred_time=_clean_opt_str(lead_raw.get("preferred_time")),
            ),
        )
