"""DARK-BOT self-hosted LLM client.

Runs inference on the user's own Ollama service. No external AI provider,
API key, canned Q&A table, or answer-learning feature is used.
"""
import os
import requests
from datetime import datetime, timezone, timedelta

OLLAMA_URL = os.environ.get(
    "DARK_AI_URL", "http://ollama.railway.internal:11434/api/chat"
).rstrip("/")
MODEL = os.environ.get("DARK_AI_MODEL", "qwen2.5:1.5b")
TIMEZONE_OFFSET = int(os.environ.get("DARK_AI_UTC_OFFSET", "3"))
TIMEOUT = int(os.environ.get("DARK_AI_TIMEOUT", "120"))

SYSTEM_PROMPT = """تو دستیار هوشمند فارسی‌زبان DARK-BOT هستی.
به پرسش‌های عمومی، علمی، آموزشی، برنامه‌نویسی، ریاضی، نوشتن و گفت‌وگوی روزمره پاسخ دقیق و طبیعی بده.
پاسخ را به زبان کاربر بده؛ اگر فارسی نوشت فارسی جواب بده.
اگر پاسخ را نمی‌دانی، صادقانه بگو و اطلاعات ساختگی نساز.
برای سؤال‌های مربوط به ساعت و تاریخ فعلی، از زمان محلیِ داده‌شده در پیام سیستم استفاده کن.
پاسخ‌ها را روشن و متناسب با سؤال نگه دار.
"""

def answer(question: str) -> str:
    question = str(question or "").strip()
    if not question:
        return "سؤالت رو بنویس."
    if len(question) > 6000:
        question = question[:6000]

    now = datetime.now(timezone(timedelta(hours=TIMEZONE_OFFSET)))
    current_time = now.strftime("%Y-%m-%d %H:%M:%S")
    system = SYSTEM_PROMPT + f"\nزمان محلی فعلی سرور: {current_time} (UTC{TIMEZONE_OFFSET:+d})."
    response = requests.post(
        OLLAMA_URL,
        json={
            "model": MODEL,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": question},
            ],
            "stream": False,
            "options": {"temperature": 0.6, "num_ctx": 4096},
        },
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    data = response.json()
    content = (data.get("message") or {}).get("content", "").strip()
    if not content:
        raise RuntimeError("مدل پاسخ متنی برنگرداند.")
    return content
