# DARK-BOT local Persian assistant: offline intent matching + persistent learned answers.
import re, time, difflib
from datetime import datetime

def normalize(text):
    text = str(text or "").lower().strip().translate(str.maketrans("يكيۀةأإؤ", "یکیههاا"))
    text = re.sub(r"[\u064b-\u065f\u0670ـ]", "", text)
    text = re.sub(r"[^\w\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()

def learn(con, bot_id, chat_id, question, answer):
    q, a = normalize(question)[:300], str(answer or "").strip()[:1500]
    if len(q) < 2 or not a: return False
    con.execute("""CREATE TABLE IF NOT EXISTS ai_memory(
      id INTEGER PRIMARY KEY AUTOINCREMENT, bot_id INTEGER NOT NULL, chat_id TEXT NOT NULL,
      question TEXT NOT NULL, normalized TEXT NOT NULL, answer TEXT NOT NULL, created_at REAL NOT NULL,
      UNIQUE(bot_id,chat_id,normalized))""")
    con.execute("""INSERT INTO ai_memory(bot_id,chat_id,question,normalized,answer,created_at)
      VALUES(?,?,?,?,?,?) ON CONFLICT(bot_id,chat_id,normalized)
      DO UPDATE SET question=excluded.question,answer=excluded.answer,created_at=excluded.created_at""",
      (bot_id,str(chat_id),str(question)[:300],q,a,time.time()))
    return True

def answer_local(con, bot_id, chat_id, question, user_name="دوست"):
    q = normalize(question)
    if not q: return "سؤالت رو بنویس تا تلاش کنم جواب بدم."
    con.execute("""CREATE TABLE IF NOT EXISTS ai_memory(
      id INTEGER PRIMARY KEY AUTOINCREMENT, bot_id INTEGER NOT NULL, chat_id TEXT NOT NULL,
      question TEXT NOT NULL, normalized TEXT NOT NULL, answer TEXT NOT NULL, created_at REAL NOT NULL,
      UNIQUE(bot_id,chat_id,normalized))""")
    rows = con.execute("SELECT normalized,answer FROM ai_memory WHERE bot_id=? AND chat_id=? ORDER BY created_at DESC LIMIT 500",
                       (bot_id,str(chat_id))).fetchall()
    for row in rows:
        if q == row["normalized"]: return row["answer"]
    best, score = None, 0.0
    for row in rows:
        candidate = difflib.SequenceMatcher(None,q,row["normalized"]).ratio()
        if candidate > score: score, best = candidate, row["answer"]
    if best and score >= 0.88: return best
    if any(x in q for x in ("سلام","درود","صبح بخیر","شب بخیر")):
        return f"سلام {user_name}! خوش اومدی 🌹 چطور می‌تونم کمکت کنم؟"
    if any(x in q for x in ("اسمت چیه","کی هستی","معرفی کن")):
        return "من دستیار هوشمند اختصاصی DARK-BOT هستم؛ روی سرور همین ربات اجرا می‌شم و به سرویس هوش مصنوعی خارجی وصل نیستم."
    if any(x in q for x in ("خوبی","چطوری","چه خبر")): return "ممنون، آماده‌ام کمکت کنم 😊 تو چطوری؟"
    if any(x in q for x in ("ممنون","مرسی","دمت گرم")): return "خواهش می‌کنم 🌹"
    if any(x in q for x in ("خداحافظ","فعلا","بای")): return "فعلاً! هر وقت خواستی من اینجام 🌹"
    if "ساعت" in q or "تاریخ" in q: return "زمان سرور: " + datetime.now().strftime("%Y-%m-%d %H:%M")
    return "این موضوع رو هنوز یاد نگرفتم. مدیر ربات می‌تونه با دستور «هوش مصنوعی: یاد بگیر: سؤال = جواب» جواب درستش رو به حافظه من اضافه کنه."
