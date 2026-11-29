import re
from dataclasses import dataclass

# All titles strictly under 20 characters (Meta Quick Reply hard limit is 20 chars)
MENU_QUICK_REPLIES: list[dict[str, str]] = [
    {"content_type": "text", "title": "Pricing (ဈေး)", "payload": "MENU_PRICING"},
    {"content_type": "text", "title": "Hours (အချိန်)", "payload": "MENU_HOURS"},
    {"content_type": "text", "title": "Classes (သင်တန်း)", "payload": "MENU_CLASSES"},
    {"content_type": "text", "title": "Free Trial", "payload": "MENU_TRIAL"},
    {"content_type": "text", "title": "Talk to Admin", "payload": "MENU_HUMAN"},
]

NON_TEXT_REPLY = (
    "ပုံ/စတစ်ကာ/အသံဖိုင် ပို့ပေးတဲ့အတွက် ကျေးဇူးတင်ပါတယ်။ "
    "မေးမြန်းလိုတာရှိရင် စာနဲ့ ရေးပို့နိုင်သလို အောက်က Menu ကိုလည်း ရွေးချယ်နိုင်ပါတယ်။\n\n"
    "Thanks for reaching out! Please type your question or pick an option below:"
)

_ASCII_COMMENT_RE = re.compile(r"\b(price|pricing|info|trial|pt)\b", re.IGNORECASE)
_BURMESE_COMMENT_KEYWORDS = (
    "ဈေး",
    "စျေး",
    "မန်ဘာ",
    "ဘယ်လောက်",
    "\u1031\u1005\u103a\u1038",
    "\u1019\u1014\u1039\u1018\u102c",
    "\u1018\u101a\u1039\u1031\u101c\u102c\u1000\u1039",
)

_PAYLOAD_REPLIES: dict[str, str] = {
    "GET_STARTED": (
        "မင်္ဂလာပါ! Iron Pulse Fitness Yangon မှ ကြိုဆိုပါတယ်။\n"
        "သိရှိလိုတဲ့ အကြောင်းအရာကို အောက်က Menu မှာ ရွေးချယ်မေးမြန်းနိုင်ပါတယ်။\n\n"
        "Welcome to Iron Pulse Fitness Yangon! Choose an option below or send us a message:"
    ),
    "MENU_PRICING": (
        "Membership & PT ဈေးနှုန်းများ (Iron Pulse Fitness):\n"
        "- Day Pass: 10,000 MMK\n"
        "- 1 Month: 95,000 MMK\n"
        "- 3 Months: 255,000 MMK\n"
        "- 6 Months: 460,000 MMK\n"
        "- 12 Months: 820,000 MMK (No registration fee)\n"
        "- Personal Training: 35,000 MMK/session | 10 sessions: 300,000 MMK\n\n"
        "Full gym floor, locker & shower included. Ask us or book a Free Trial below!"
    ),
    "MENU_HOURS": (
        "Gym ဖွင့်ချိန်နှင့် လိပ်စာ (Hours & Location):\n"
        "- Mon - Sat: 6:00 AM - 10:00 PM\n"
        "- Sunday: 7:00 AM - 8:00 PM\n"
        "- Public Holidays: 8:00 AM - 6:00 PM\n"
        "- Address: No. 42, Pyay Road, Sanchaung Township, Yangon\n"
        "- Phone: 09-4000-12345"
    ),
    "MENU_CLASSES": (
        "Group Classes အချိန်ဇယား (Included in membership):\n"
        "- HIIT Burn: Mon / Wed / Fri (6:30 PM)\n"
        "- Zumba Fitness: Tue / Thu (6:00 PM), Sat (10:00 AM)\n"
        "- Strength & Conditioning: Tue / Thu / Sat (7:00 PM)\n"
        "- Morning Mobility & Yoga: Sat / Sun (8:00 AM)"
    ),
    "MENU_TRIAL": (
        "1-Day Free Trial (ပထမဆုံးအကြိမ် လာရောက်သူများအတွက်):\n"
        "အခမဲ့ ၁ ရက် စမ်းသပ်ကစားခွင့် ရယူလိုပါက နာမည်၊ ဖုန်းနံပါတ်နှင့် လာလိုသည့်အချိန်ကို စာပို့ပေးပါခင်ဗျာ။\n\n"
        "To claim your 1-day free trial pass, please reply with your name, phone number, and preferred time!"
    ),
    "MENU_HUMAN": (
        "Admin နှင့် တိုက်ရိုက်ချိတ်ဆက်ပေးနေပါပြီ။ ခေတ္တစောင့်ဆိုင်းပေးပါခင်ဗျာ။\n\n"
        "Connecting you to a human admin now. Someone from our team will reply shortly!"
    ),
}


@dataclass(frozen=True)
class RuleResponse:
    text: str
    quick_replies: list[dict[str, str]] | None = None
    trigger_handover: bool = False


@dataclass(frozen=True)
class CommentRuleResponse:
    public_text: str
    private_text: str
    quick_replies: list[dict[str, str]]


def handle_payload(payload: str) -> RuleResponse | None:
    """Match Layer 1 Quick Reply payloads and postbacks at $0 AI cost."""
    text = _PAYLOAD_REPLIES.get(payload)
    if text is None:
        return None
    if payload == "MENU_HUMAN":
        return RuleResponse(text=text, quick_replies=None, trigger_handover=True)
    return RuleResponse(text=text, quick_replies=MENU_QUICK_REPLIES, trigger_handover=False)


def match_comment(message: str) -> CommentRuleResponse | None:
    """Match Layer 1 feed comment trigger keywords (Burmese Unicode/Zawgyi + English)."""
    if not message:
        return None
    lower = message.lower()
    matched = bool(_ASCII_COMMENT_RE.search(lower)) or any(
        kw in lower for kw in _BURMESE_COMMENT_KEYWORDS
    )
    if not matched:
        return None
    return CommentRuleResponse(
        public_text=(
            "စိတ်ဝင်စားပေးလို့ ကျေးဇူးတင်ပါတယ်ခင်ဗျာ။ အသေးစိတ်ကို Messenger Inbox ထဲ ပို့ပေးထားပါတယ် 🙌 "
            "Sent you the details via DM!"
        ),
        private_text=(
            "မင်္ဂလာပါ! Comment မှာ မေးမြန်းထားတဲ့ Gym အသေးစိတ်ကို အောက်က Menu မှာ ကြည့်ရှုနိုင်သလို "
            "မေးချင်တာရှိရင်လည်း တိုက်ရိုက်စာပို့နိုင်ပါတယ်။\n\n"
            "Hi! Thanks for commenting. Tap an option below for pricing, hours, classes, or a free trial:"
        ),
        quick_replies=MENU_QUICK_REPLIES,
    )
