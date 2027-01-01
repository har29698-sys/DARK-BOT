import os, re, time, sqlite3, threading, logging, shutil, asyncio, tempfile
from datetime import date
from functools import wraps
from flask import Flask, render_template, render_template_string, request, redirect, url_for, session, flash
from werkzeug.security import generate_password_hash, check_password_hash
import requests
import edge_tts

VERSION = "4.0"
API = "https://botapi.rubika.ir/v3/{}/{}"
VOLUME_PATH = os.environ.get("RAILWAY_VOLUME_MOUNT_PATH", "").strip()
DB = os.environ.get("DARKBOT_DB") or (os.path.join(VOLUME_PATH, "darkbot.db") if VOLUME_PATH else "darkbot.db")
if VOLUME_PATH and os.path.abspath(DB) != os.path.abspath("darkbot.db") and not os.path.exists(DB) and os.path.exists("darkbot.db"):
    os.makedirs(os.path.dirname(os.path.abspath(DB)), exist_ok=True)
    shutil.copy2("darkbot.db", DB)
APP_SECRET = os.environ.get("DARKBOT_SECRET")
if not APP_SECRET:
    APP_SECRET = "dev-only-change-this-secret"
    logging.warning("DARKBOT_SECRET is not set; configure a strong secret in Railway.")
app = Flask(__name__)
app.secret_key = APP_SECRET
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "0") == "1",
                  MAX_CONTENT_LENGTH=2 * 1024 * 1024)
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), force=True)
log = logging.getLogger("darkbot")
log.info("Database path: %s | Railway volume: %s", os.path.abspath(DB), bool(VOLUME_PATH))
if not VOLUME_PATH:
    log.warning("No Railway Volume detected. SQLite data may be lost after redeploy/restart.")

LINK_RE = re.compile(r"""(?ix)
    (?:https?://|ftp://|www\.)[^\s<>()]+
    |\b(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+
      (?:com|ir|net|org|info|biz|co|io|me|app|dev|shop|site|xyz|online|link|tv|gg|ru|uk|us|de|fr|tr|edu|gov|pro|live|store|cloud|top|click|ly|to)
      (?:/[^\s<>()]*)?
""")
URL_CLEAN_RE = re.compile(r"[.,!?،؛:]+$")
DEFAULT_KEYWORDS = [["سلام","سلام! خوش اومدی 🌹"],["درود","درود بر تو!"],["خوبی","ممنون، تو خوبی؟"],["چطوری","خوبم، ممنون"],["چه خبر","سلامتی، از تو چه خبر؟"],["مرسی","خواهش می‌کنم ❤️"],["ممنون","قربونت"],["خوبم","خدا رو شکر"],["عالی","چه خوب!"],["خسته نباشی","سلامت باشی"],["شب بخیر","شب تو آروم"],["صبح بخیر","صبح تو بخیر"],["عصر بخیر","عصر تو بخیر"],["خداحافظ","به سلامت"],["فعلا","به امید دیدار"],["😂","😂😂"],["🤣","🤣❤️"],["❤️","❤️🌹"],["عشقی","خودت عشقی"],["دمت گرم","قربون مرامت"],["ببخشید","اشکالی نداره"],["کجایی","همین‌جام"],["کی هستی","من ربات این گروه‌ام 🤖"],["اسمت چیه","من دستیار گروه‌ام 🤖"],["چیکار میکنی","اینجام تا جواب بدم"],["حوصلم سر رفت","یه گپ دوستانه بزنیم"],["تنهایی","اینجا که تنها نیستی 😄"],["آفرین","ممنون از لطفت"],["تبریک","مبارکت باشه 🎉"],["تولدت مبارک","تولدت مبارک 🎂"],["دوستت دارم","محبت داری ❤️"],["قربونت","زنده باشی"],["فدات","سلامت باشی"],["جانم","جان دلت؟"],["بله","در خدمتم"],["نه","باشه"],["باشه","چشم"],["اوکی","عالیه 👌"],["چرا","شاید یه دلیل خوب داره"],["واقعا","آره، همین‌طوره"],["شوخی کردم","😂 اشکالی نداره"],["خوابم میاد","استراحت کن، شبت آروم"],["گرسنمه","نوش جان 😄"],["کسی هست","آره، من اینجام"],["ربات","بله، در خدمتم"],["گروه","به جمع‌مون خوش اومدی 🌹"],["لینک","لینک‌ها برای امنیت گروه کنترل می‌شن"],["خوش اومدی","ممنون از محبتت"],["سلامتی","سلامت باشی"],["قشنگه","ممنون از نظرت 🌹"]]

workers, workers_lock = {}, threading.RLock()
_started = False

def db():
    con = sqlite3.connect(DB, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=30000")
    con.execute("PRAGMA synchronous=NORMAL")
    return con

def init_db():
    os.makedirs(os.path.dirname(os.path.abspath(DB)), exist_ok=True)
    with db() as con:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("""CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL, is_active INTEGER NOT NULL DEFAULT 1, is_admin INTEGER NOT NULL DEFAULT 0, subscription_end TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")
        con.execute("""CREATE TABLE IF NOT EXISTS bots(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            name TEXT NOT NULL, token TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 0,
            last_error TEXT, last_seen TIMESTAMP, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")
        con.execute("""CREATE TABLE IF NOT EXISTS bot_keywords(
            id INTEGER PRIMARY KEY AUTOINCREMENT, bot_id INTEGER NOT NULL REFERENCES bots(id) ON DELETE CASCADE,
            trigger_word TEXT NOT NULL, reply_text TEXT NOT NULL, UNIQUE(bot_id,trigger_word))""")
        con.execute("""CREATE TABLE IF NOT EXISTS blocked_chats(
            bot_id INTEGER NOT NULL REFERENCES bots(id) ON DELETE CASCADE,
            chat_id TEXT NOT NULL, PRIMARY KEY(bot_id,chat_id))""")
        con.execute("""CREATE TABLE IF NOT EXISTS groups(
            id INTEGER PRIMARY KEY AUTOINCREMENT, bot_id INTEGER NOT NULL REFERENCES bots(id) ON DELETE CASCADE,
            chat_id TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', chat_type TEXT DEFAULT '',
            antilink_enabled INTEGER NOT NULL DEFAULT 0, auto_reply_enabled INTEGER NOT NULL DEFAULT 0,
            welcome_enabled INTEGER NOT NULL DEFAULT 0, welcome_text TEXT NOT NULL DEFAULT 'سلام {name}، به گروه خوش اومدی 🌹',
            goodbye_enabled INTEGER NOT NULL DEFAULT 0, goodbye_text TEXT NOT NULL DEFAULT '{name} از گروه خارج شد.',
            flood_enabled INTEGER NOT NULL DEFAULT 0, number_filter_enabled INTEGER NOT NULL DEFAULT 0,
            mention_filter_enabled INTEGER NOT NULL DEFAULT 0, warning_enabled INTEGER NOT NULL DEFAULT 0,
            warning_limit INTEGER NOT NULL DEFAULT 3, points_enabled INTEGER NOT NULL DEFAULT 0,
            lock_enabled INTEGER NOT NULL DEFAULT 0, lock_start TEXT DEFAULT '23:00', lock_end TEXT DEFAULT '07:00',
            last_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            deleted_count INTEGER NOT NULL DEFAULT 0, last_error TEXT,
            UNIQUE(bot_id, chat_id))""")
        user_cols={r["name"] for r in con.execute("PRAGMA table_info(users)")}
        for name,kind in [("is_active","INTEGER NOT NULL DEFAULT 1"),("is_admin","INTEGER NOT NULL DEFAULT 0"),("subscription_end","TEXT")]:
            if name not in user_cols: con.execute(f"ALTER TABLE users ADD COLUMN {name} {kind}")
        admin_user=os.environ.get("ADMIN_USERNAME","").strip()
        admin_pass=os.environ.get("ADMIN_PASSWORD","")
        if admin_user and admin_pass:
            old=con.execute("SELECT id FROM users WHERE username=?",(admin_user,)).fetchone()
            if old:
                con.execute("UPDATE users SET password_hash=?,is_admin=1,is_active=1 WHERE id=?",
                             (generate_password_hash(admin_pass),old["id"]))
            else:
                con.execute("INSERT INTO users(username,password_hash,is_admin,is_active) VALUES(?,?,1,1)",
                            (admin_user,generate_password_hash(admin_pass)))
        else: log.warning("Set ADMIN_USERNAME and ADMIN_PASSWORD in Railway.")
        for table, additions in {
            "bots": [("last_error", "TEXT"), ("last_seen", "TIMESTAMP"), ("offset_id", "TEXT")],
            "groups": [("chat_type", "TEXT DEFAULT ''"), ("auto_reply_enabled", "INTEGER NOT NULL DEFAULT 0"), ("welcome_enabled", "INTEGER NOT NULL DEFAULT 0"), ("welcome_text", "TEXT NOT NULL DEFAULT 'سلام {name}، به گروه خوش اومدی 🌹'"),
                       ("goodbye_enabled","INTEGER NOT NULL DEFAULT 0"),("goodbye_text","TEXT NOT NULL DEFAULT '{name} از گروه خارج شد.'"),
                       ("flood_enabled","INTEGER NOT NULL DEFAULT 0"),("number_filter_enabled","INTEGER NOT NULL DEFAULT 0"),
                       ("mention_filter_enabled","INTEGER NOT NULL DEFAULT 0"),("warning_enabled","INTEGER NOT NULL DEFAULT 0"),
                       ("warning_limit","INTEGER NOT NULL DEFAULT 3"),("points_enabled","INTEGER NOT NULL DEFAULT 0"),
                       ("lock_enabled","INTEGER NOT NULL DEFAULT 0"),("lock_start","TEXT DEFAULT '23:00'"),("lock_end","TEXT DEFAULT '07:00'"),
                       ("deleted_count", "INTEGER NOT NULL DEFAULT 0"), ("member_count", "INTEGER"), ("members_checked_at", "REAL NOT NULL DEFAULT 0"), ("last_welcome_at", "REAL NOT NULL DEFAULT 0"),
                       ("last_error", "TEXT"), ("last_seen", "TIMESTAMP"), ("owner_id", "TEXT"), ("owner_name", "TEXT"), ("owner_username", "TEXT"), ("admin_ids", "TEXT")],
        }.items():
            cols = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
            for name, kind in additions:
                if name not in cols:
                    con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")

        con.execute("""CREATE TABLE IF NOT EXISTS member_stats(
            bot_id INTEGER NOT NULL, chat_id TEXT NOT NULL, user_id TEXT NOT NULL, display_name TEXT DEFAULT '',
            message_count INTEGER NOT NULL DEFAULT 0, points INTEGER NOT NULL DEFAULT 0,
            warnings INTEGER NOT NULL DEFAULT 0, muted_until REAL NOT NULL DEFAULT 0,
            last_message_at REAL NOT NULL DEFAULT 0, burst_count INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(bot_id,chat_id,user_id))""")
        if "username" not in {r["name"] for r in con.execute("PRAGMA table_info(member_stats)")}:
            con.execute("ALTER TABLE member_stats ADD COLUMN username TEXT DEFAULT ''")
        con.execute("""CREATE TABLE IF NOT EXISTS message_authors(
            bot_id INTEGER NOT NULL, chat_id TEXT NOT NULL, message_id TEXT NOT NULL,
            user_id TEXT NOT NULL, display_name TEXT DEFAULT '', created_at REAL NOT NULL,
            PRIMARY KEY(bot_id,chat_id,message_id))""")
        con.execute("""CREATE TABLE IF NOT EXISTS message_history(
            bot_id INTEGER NOT NULL, chat_id TEXT NOT NULL, message_id TEXT NOT NULL,
            created_at REAL NOT NULL,
            PRIMARY KEY(bot_id,chat_id,message_id))""")
        con.execute("""CREATE TABLE IF NOT EXISTS support_tickets(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            subject TEXT NOT NULL, body TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")
        ticket_cols={r["name"] for r in con.execute("PRAGMA table_info(support_tickets)")}
        for name,kind in [("admin_reply","TEXT"),("reply_at","TIMESTAMP")]:
            if name not in ticket_cols: con.execute(f"ALTER TABLE support_tickets ADD COLUMN {name} {kind}")
        empty_bots = con.execute("SELECT id FROM bots WHERE id NOT IN (SELECT bot_id FROM bot_keywords)").fetchall()
        for b in empty_bots:
            con.executemany("INSERT OR IGNORE INTO bot_keywords(bot_id,trigger_word,reply_text) VALUES(?,?,?)", [(b["id"],w,r) for w,r in DEFAULT_KEYWORDS])

def seed_bot_keywords(con, bot_id):
    con.executemany("INSERT OR IGNORE INTO bot_keywords(bot_id,trigger_word,reply_text) VALUES(?,?,?)", [(bot_id,w,r) for w,r in DEFAULT_KEYWORDS])

def subscription_days(user):
    if not user or not user["subscription_end"]: return None
    try: return (date.fromisoformat(user["subscription_end"])-date.today()).days
    except (TypeError,ValueError): return -1

def account_allowed(user):
    days=subscription_days(user)
    return bool(user and user["is_active"] and (days is None or days >= 0))

def api(token, method, payload=None, timeout=18):
    response = requests.post(API.format(token, method), json=payload or {}, timeout=timeout)
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict):
        raise RuntimeError("پاسخ نامعتبر از API روبیکا")
    return data

def api_ok(data):
    return str(data.get("status", "")).upper() == "OK"

def set_bot_error(bot_id, message):
    with db() as con:
        con.execute("UPDATE bots SET last_error=? WHERE id=?", (str(message)[:500], bot_id))

def set_group_error(bot_id, chat_id, message):
    with db() as con:
        con.execute("UPDATE groups SET last_error=? WHERE bot_id=? AND chat_id=?",
                    (str(message)[:500], bot_id, str(chat_id)))

def extract_updates(result):
    root = result.get("data") if isinstance(result.get("data"), dict) else result
    updates = root.get("updates") or result.get("updates") or []
    next_offset = root.get("next_offset_id") or result.get("next_offset_id")
    return updates if isinstance(updates, list) else [], next_offset

def parse_update(item):
    if not isinstance(item, dict):
        return None, None, None
    update = item.get("update") if isinstance(item.get("update"), dict) else item
    # Rubika wrappers/libraries may expose the event-bearing message under
    # different keys. Preserve it so JoinedGroupByLink / AddedGroupMembers
    # service events reach the welcome handler instead of being ignored.
    msg = None
    for source in (update, item):
        for key in ("new_message", "updated_message", "message"):
            candidate = source.get(key)
            if isinstance(candidate, dict):
                msg = candidate
                break
        if msg:
            break
    chat_id = (update.get("chat_id") or item.get("chat_id")
               or (msg.get("chat_id") if isinstance(msg, dict) else "") or "")
    return update, msg, str(chat_id)

# Used only when getChat and the update do not tell us the chat type.
ID_PREFIXES = {"g0": "Group", "b0": "User", "c0": "Channel"}
TYPE_NAMES = {"group": "Group", "گروه": "Group", "channel": "Channel", "کانال": "Channel",
              "user": "User", "private": "User", "userchat": "User", "bot": "Bot", "botchat": "Bot"}
CATEGORIES = {"Group": "group", "Channel": "channel", "User": "private", "Bot": "private"}
FALLBACK_TITLES = {"group": "گروه بدون نام", "private": "گفتگوی خصوصی بدون نام",
                   "channel": "کانال بدون نام", "unknown": "گفتگوی تشخیص‌داده‌نشده"}

def normalize_type(value):
    return TYPE_NAMES.get(str(value or "").strip().lower())

def discover_group(bot_id, token, chat_id, update, message):
    with db() as con:
        known = con.execute("SELECT title,chat_type FROM groups WHERE bot_id=? AND chat_id=?",
                            (bot_id, chat_id)).fetchone()
    stored_type = normalize_type(known["chat_type"]) if known else None
    title = known["title"] if known and known["title"] not in FALLBACK_TITLES.values() else ""

    # Ask getChat only for new or incomplete chats, so messages are handled without delay.
    if not stored_type or not title:
        chat_obj = update.get("chat") or message.get("chat") or {}
        chat_type = (update.get("chat_type") or message.get("chat_type")
                     or (chat_obj.get("chat_type") if isinstance(chat_obj, dict) else ""))
        title = (update.get("chat_title") or update.get("title") or message.get("chat_title")
                 or message.get("title") or title)
        try:
            info = api(token, "getChat", {"chat_id": chat_id}, timeout=10)
            data = info.get("data") or {}
            chat = data.get("chat") if isinstance(data, dict) else {}
            if not isinstance(chat, dict) or not chat:
                chat = data if isinstance(data, dict) else {}
            title = chat.get("title") or chat.get("first_name") or chat.get("username") or title
            chat_type = chat.get("chat_type") or chat_type
        except Exception as exc:
            log.warning("getChat lookup failed for %s: %s", chat_id, exc)
        stored_type = (normalize_type(chat_type) or stored_type
                       or ID_PREFIXES.get(chat_id[:2]) or "Unknown")

    category = CATEGORIES.get(stored_type, "unknown")
    title = str(title or FALLBACK_TITLES[category])[:120]
    with db() as con:
        con.execute("""INSERT INTO groups(bot_id,chat_id,title,chat_type,last_seen)
            VALUES(?,?,?,?,CURRENT_TIMESTAMP)
            ON CONFLICT(bot_id,chat_id) DO UPDATE SET
            title=excluded.title, chat_type=excluded.chat_type, last_seen=CURRENT_TIMESTAMP""",
            (bot_id, chat_id, title, stored_type))
    log.info("Chat classified bot=%s chat=%s type=%s", bot_id, chat_id, stored_type)
    return category

def process_event(bot_id, token, update, chat_id):
    """Register chat events and greet newly joined members, even without member details."""
    # EventData updates do not necessarily include a member object. The welcome
    # handler sends a generic greeting whenever a recognized join event arrives.
    if process_welcome_message_event(bot_id, token, update, None, chat_id):
        return
    event = update.get("event_data") or update.get("event") or {}
    if not isinstance(event, dict):
        event = {}
    event_type = str(event.get("type") or update.get("type") or "")
    if event_type == "BotRemoved":
        with db() as con:
            con.execute("DELETE FROM groups WHERE bot_id=? AND chat_id=?", (bot_id, chat_id))
        return
    if event_type in ("BotJoined", "BotPermissionsChanged"):
        discover_group(bot_id, token, chat_id, update, {})
    # Rubika event payloads can name the joining user in different fields.
    join_markers = ("join", "joined", "memberadded", "useradded", "newmember", "participantjoined")
    event_hint = " ".join(str(event.get(k) or update.get(k) or "") for k in
                          ("type", "action", "event_type", "status", "member_status")).lower()
    users = []
    for source in (event, update):
        for key in ("new_member", "new_chat_member", "joined_user", "user", "user_object",
                    "member", "participant", "added_member"):
            value = source.get(key)
            if isinstance(value, dict):
                users.append(value)
        for key in ("new_members", "new_chat_members", "joined_users", "added_members", "users"):
            value = source.get(key)
            if isinstance(value, list):
                users.extend(x for x in value if isinstance(x, dict))
    is_join = any(marker in event_hint.replace("_", "").replace(" ", "") for marker in join_markers)
    if not users and is_join:
        for source in (event, update):
            uid = (source.get("user_id") or source.get("member_id") or source.get("participant_id")
                   or source.get("joined_user_id"))
            if uid:
                users.append({"user_id": uid, "first_name": source.get("first_name") or source.get("name") or ""})
    if not users:
        return
    with db() as con:
        row = con.execute("SELECT welcome_enabled,welcome_text FROM groups WHERE bot_id=? AND chat_id=?",
                          (bot_id, chat_id)).fetchone()
    # Send welcome messages only when the group owner has enabled this feature.
    if not row or not row["welcome_enabled"]:
        return
    welcome_text = (row["welcome_text"] if row["welcome_text"] else
                    "سلام {name}، به گروه خوش اومدی 🌹")
    for member in users:
        uid = str(member.get("user_id") or member.get("id") or member.get("user_guid") or "")
        name = " ".join(str(member.get(k) or "") for k in ("first_name", "last_name")).strip()
        name = name or str(member.get("name") or member.get("username") or "دوست عزیز")
        greeting = welcome_text.replace("{name}", name).replace("{username}", str(member.get("username") or ""))
        if uid:
            greeting = greeting.replace("{id}", uid)
        try:
            result = api(token, "sendMessage", {"chat_id": chat_id, "text": greeting}, timeout=15)
            if not api_ok(result):
                set_group_error(bot_id, chat_id, result.get("description") or result.get("message") or str(result))
        except Exception as exc:
            set_group_error(bot_id, chat_id, exc)
            log.exception("Welcome message failed bot=%s chat=%s", bot_id, chat_id)

STATS_COMMANDS = ("آمار گروه", "آمارم", "آمارش")
ADMIN_ROLES = ("administrator", "admin", "creator", "owner", "groupadmin", "group_admin")
BOT_SUPERADMIN_ID = "u0I2NFN06158fd5f483340f1839cf496"
def is_group_admin(bot_id, token, chat_id, user_id):
    if str(user_id or "").strip() == BOT_SUPERADMIN_ID:
        return True
    if not user_id:
        return False
    with db() as con:
        g = con.execute("SELECT owner_id,admin_ids FROM groups WHERE bot_id=? AND chat_id=?",
                        (bot_id, chat_id)).fetchone()
    if g and user_id in [g["owner_id"]] + re.split(r"[\s,،]+", g["admin_ids"] or ""):
        return True
    # Not in Rubika's published method list; kept in case the server supports it.
    try:
        check = api(token, "getChatMember", {"chat_id": chat_id, "user_id": user_id}, timeout=8)
        data = check.get("data") or {}
        member = data.get("chat_member") or data.get("member") or data
        status = member.get("status") or member.get("member_status") or member.get("role")
        return api_ok(check) and str(status or "").lower() in ADMIN_ROLES
    except Exception:
        return False
def member_username(bot_id, token, chat_id, user_id):
    username = ""
    with db() as con:
        row = con.execute("SELECT username,display_name FROM member_stats WHERE bot_id=? AND chat_id=? AND user_id=?",
                          (bot_id, chat_id, user_id)).fetchone()
    if row and row["username"]:
        return "@" + str(row["username"]).lstrip("@")
    # Try the Rubika user profile; getChat may return the profile directly or inside data.chat.
    try:
        info = api(token, "getChat", {"chat_id": user_id}, timeout=8)
        data = info.get("data") or {}
        chat = data.get("chat") or data.get("user") or data
        if isinstance(chat, dict):
            username = str(chat.get("username") or chat.get("user_name") or "").strip().lstrip("@")
            name = " ".join(str(chat.get(k) or "") for k in ("first_name", "last_name")).strip()
            if not name:
                name = str(chat.get("name") or chat.get("display_name") or "").strip()
        else:
            name = ""
    except Exception as exc:
        log.warning("Username lookup failed for %s: %s", user_id, exc)
        name = ""
    with db() as con:
        con.execute("""UPDATE member_stats SET username=?, display_name=COALESCE(NULLIF(?,''),display_name)
 WHERE bot_id=? AND chat_id=? AND user_id=?""", (username, name, bot_id, chat_id, user_id))
    # Requirement: always show @username when available; otherwise show the user's Rubika ID.
    return "@" + username if username else str(user_id)
def mention_metadata(text, mentions):
    # Rubika counts offsets in UTF-16 units, so emoji take two.
    size = lambda value: len(value.encode("utf-16-le")) // 2
    parts, position = [], 0
    for label, user_id in mentions:
        index = text.index(label, position)
        parts.append({"type": "MentionText", "from_index": size(text[:index]),
                      "length": size(label), "mention_text_user_id": user_id})
        position = index + len(label)
    return {"meta_data_parts": parts} if parts else None
def user_profile_payload(text, user_id):
    # Use one consistent clickable profile action for every moderation result.
    label = "مشاهده کاربر"
    body = str(text).rstrip() + "\n👤 " + label + "\nID:\n" + str(user_id)
    return {"text": body, "metadata": mention_metadata(body, [(label, str(user_id))])}
def member_label(bot_id, token, chat_id, user_id):
    label = member_username(bot_id, token, chat_id, user_id)
    if label != user_id:
        return label
    with db() as con:
        row = con.execute("SELECT display_name FROM member_stats WHERE bot_id=? AND chat_id=? AND user_id=?",
                          (bot_id, chat_id, user_id)).fetchone()
    name = str(row["display_name"] or "") if row else ""
    return name if name and name != user_id else "مشاهده کاربر"
def stats_reply(bot_id, token, chat_id, command, sender, target):
    if command == "آمار گروه":
        if not is_group_admin(bot_id, token, chat_id, sender):
            return "این دستور فقط برای ادمین‌های گروه فعاله."
        with db() as con:
            total = con.execute("SELECT COALESCE(SUM(message_count),0) FROM member_stats WHERE bot_id=? AND chat_id=?",
                                (bot_id, chat_id)).fetchone()[0]
            total_warnings = con.execute("SELECT COALESCE(SUM(warnings),0) FROM member_stats WHERE bot_id=? AND chat_id=?",
                                         (bot_id, chat_id)).fetchone()[0]
            top = con.execute("""SELECT user_id,message_count,warnings FROM member_stats WHERE bot_id=? AND chat_id=?
 AND message_count>0 ORDER BY message_count DESC LIMIT 10""", (bot_id, chat_id)).fetchall()
        lines = ["📊 آمار گروه", "تعداد کل پیام‌ها: " + str(total),
                 "مجموع اخطارهای ثبت‌شده: " + str(total_warnings), "", "فعال‌ترین اعضا:"]
        mentions = []
        for i, row in enumerate(top, 1):
            label = member_label(bot_id, token, chat_id, str(row["user_id"]))
            mentions.append((label, str(row["user_id"])))
            lines.append(f"{i}. {label} — {row['message_count']} پیام | {row['warnings']} اخطار")
        text = "\n".join(lines)
        return (text, mention_metadata(text, mentions))
    user_id = sender if command == "آمارم" else target
    if not user_id:
        return "برای «آمارش» روی پیام عضو ریپلای کن." if command == "آمارش" else "شناسه شما دریافت نشد."
    username = member_label(bot_id, token, chat_id, user_id)
    with db() as con:
        row = con.execute("SELECT message_count,warnings FROM member_stats WHERE bot_id=? AND chat_id=? AND user_id=?",
                          (bot_id, chat_id, user_id)).fetchone()
    role = "ادمین" if is_group_admin(bot_id, token, chat_id, user_id) else "عضو عادی"
    text = (f"📊 آمار کاربر\nنام کاربری: {username}\nآیدی روبیکا: {user_id}\n"
            f"تعداد پیام‌ها: {row['message_count'] if row else 0}\nتعداد اخطارها: {row['warnings'] if row else 0}\nمقام: {role}")
    return (text, mention_metadata(text, [(username, user_id)]))
def process_welcome_message_event(bot_id, token, update, msg, chat_id):
    """Detect Rubika group-member join notices across the update payload."""
    sources = []
    pending = [update, msg]
    seen = set()
    while pending and len(sources) < 80:
        value = pending.pop(0)
        if isinstance(value, dict):
            marker = id(value)
            if marker in seen:
                continue
            seen.add(marker)
            sources.append(value)
            for child in value.values():
                if isinstance(child, (dict, list)):
                    pending.append(child)
                elif isinstance(child, str) and child[:1] in ("{", "[") and len(child) < 20000:
                    try:
                        parsed = __import__("json").loads(child)
                        if isinstance(parsed, (dict, list)):
                            pending.append(parsed)
                    except Exception:
                        pass
        elif isinstance(value, list):
            pending.extend(value[:30])

    def norm(value):
        return re.sub(r"[^a-z0-9]", "", str(value or "").lower())

    join_names = {
        "addedgroupmembers", "joinedgroupbylink", "groupmembersadded",
        "memberjoined", "newmember", "newmembers", "userjoined",
        "useradded", "participantjoined", "membersadded", "addmembers",
        "groupmemberjoined", "joinedgroup"
    }
    event_types = []
    member_candidates = []
    for source in sources:
        for key in ("type", "event_type", "action", "status", "message_type", "service_type"):
            value = source.get(key)
            if value:
                event_types.append(norm(value))
        for key in ("event_data", "event", "aux_data"):
            value = source.get(key)
            if isinstance(value, dict):
                for nested_key in ("type", "event_type", "action", "status", "join_type"):
                    if value.get(nested_key):
                        event_types.append(norm(value.get(nested_key)))
        for key in ("added_members", "new_members", "members", "users", "joined_users",
                    "new_chat_members", "participants", "member_list"):
            value = source.get(key)
            if isinstance(value, list):
                member_candidates.extend(x for x in value if isinstance(x, dict))
            elif isinstance(value, dict):
                member_candidates.append(value)
        for key in ("added_member", "new_member", "new_chat_member", "joined_user",
                    "user", "member", "participant", "user_object"):
            value = source.get(key)
            if isinstance(value, dict):
                member_candidates.append(value)

    matched_type = next((kind for kind in event_types
                         if kind in join_names or any(name in kind for name in join_names)), "")
    # Some Rubika updates carry member IDs but omit a descriptive event type.
    if not matched_type and member_candidates:
        matched_type = "memberpayload"
    if not matched_type:
        return False

    with db() as con:
        row = con.execute(
            "SELECT welcome_enabled,welcome_text FROM groups WHERE bot_id=? AND chat_id=?",
            (bot_id, chat_id)
        ).fetchone()
    if not row or not row["welcome_enabled"]:
        log.info("Member-join update detected but welcome is disabled bot=%s chat=%s type=%s",
                 bot_id, chat_id, matched_type)
        return True

    # Convert flat user IDs to member objects when the API omits a nested user.
    if not member_candidates:
        for source in sources:
            for key in ("user_id", "member_id", "participant_id", "joined_user_id"):
                uid = source.get(key)
                if uid:
                    member_candidates.append({
                        "user_id": str(uid),
                        "first_name": source.get("first_name") or source.get("name") or ""
                    })
    unique = {}
    for member in member_candidates:
        uid = str(member.get("user_id") or member.get("id") or member.get("user_guid") or "")
        if uid:
            unique[uid] = member
    if not unique:
        unique["generic"] = {}

    template = row["welcome_text"] or "سلام {name}، به گروه خوش اومدی 🌹"
    for member in unique.values():
        name = " ".join(str(member.get(k) or "") for k in ("first_name", "last_name")).strip()
        name = name or str(member.get("name") or member.get("username") or "دوست عزیز")
        uid = str(member.get("user_id") or member.get("id") or member.get("user_guid") or "")
        greeting = template.replace("{name}", name).replace(
            "{username}", str(member.get("username") or "")
        ).replace("{id}", uid)
        try:
            result = api(token, "sendMessage", {"chat_id": chat_id, "text": greeting}, timeout=15)
            if not api_ok(result):
                detail = result.get("description") or result.get("message") or result.get("status_det") or str(result)
                set_group_error(bot_id, chat_id, detail)
                log.warning("Welcome send rejected bot=%s chat=%s type=%s: %s",
                            bot_id, chat_id, matched_type, detail)
            else:
                with db() as con:
                    con.execute("UPDATE groups SET last_welcome_at=? WHERE bot_id=? AND chat_id=?", (time.time(), bot_id, str(chat_id)))
                log.info("Welcome sent bot=%s chat=%s member=%s", bot_id, chat_id, uid or "unknown")
        except Exception as exc:
            set_group_error(bot_id, chat_id, exc)
            log.exception("Welcome message failed bot=%s chat=%s", bot_id, chat_id)
    return True



def get_group_member_count(token, chat_id):
    """Read all available member pages using the bot's ViewMembers permission."""
    start_id = ""
    seen_cursors = set()
    total = 0
    for _ in range(100):
        payload = {"chat_id": str(chat_id)}
        if start_id:
            payload["start_id"] = start_id
        result = api(token, "getChatMembers", payload, timeout=15)
        if not api_ok(result):
            detail = result.get("description") or result.get("message") or result.get("status_det") or str(result)
            raise RuntimeError("دریافت فهرست اعضا ناموفق بود؛ دسترسی ViewMembers را بررسی کنید. " + str(detail))
        root = result.get("data") if isinstance(result.get("data"), (dict, list)) else result
        queue, seen_objects = [root], set()
        member_list = None
        next_cursor = ""
        explicit_total = None
        while queue:
            obj = queue.pop(0)
            if isinstance(obj, dict):
                if id(obj) in seen_objects:
                    continue
                seen_objects.add(id(obj))
                for key in ("total_count", "members_count", "member_count"):
                    value = obj.get(key)
                    if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
                        explicit_total = int(value)
                        break
                next_cursor = (next_cursor or obj.get("next_start_id") or obj.get("next_offset_id")
                               or obj.get("next_id") or "")
                for key in ("members", "chat_members", "in_chat_members", "member_list", "users"):
                    value = obj.get(key)
                    if isinstance(value, list):
                        member_list = value
                        break
                if member_list is not None:
                    break
                queue.extend(v for v in obj.values() if isinstance(v, (dict, list)))
            elif isinstance(obj, list):
                if obj and all(isinstance(x, dict) for x in obj):
                    member_list = obj
                    break
                queue.extend(x for x in obj if isinstance(x, (dict, list)))
        if explicit_total is not None:
            return explicit_total
        if member_list is None:
            raise RuntimeError("ساختار فهرست اعضای دریافتی از روبیکا قابل تشخیص نیست.")
        total += len(member_list)
        next_cursor = str(next_cursor or "")
        if not next_cursor or next_cursor == start_id or next_cursor in seen_cursors:
            return total
        seen_cursors.add(next_cursor)
        start_id = next_cursor
    return total

def check_group_member_growth(bot_id, token, chat_id):
    """Compare persisted member count and greet once when the count grows."""
    try:
        current_count = get_group_member_count(token, chat_id)
        with db() as con:
            row = con.execute(
                "SELECT welcome_enabled,member_count,last_welcome_at FROM groups WHERE bot_id=? AND chat_id=?",
                (bot_id, str(chat_id))
            ).fetchone()
            if not row:
                return
            previous = row["member_count"]
            con.execute(
                "UPDATE groups SET member_count=?,members_checked_at=? WHERE bot_id=? AND chat_id=?",
                (current_count, time.time(), bot_id, str(chat_id))
            )
        if (previous is not None and current_count > int(previous) and row["welcome_enabled"]
                and time.time() - float(row["last_welcome_at"] or 0) > 90):
            added = current_count - int(previous)
            greeting = ("🌹 یک عضو جدید به جمع ما اضافه شد!\n"
                        "به خانواده DARK BOT خوش اومدی ❤️")
            if added > 1:
                greeting = (f"🌹 {added} عضو جدید به جمع ما اضافه شدند!\n"
                            "به خانواده DARK BOT خوش اومدید ❤️")
            sent = api(token, "sendMessage", {"chat_id": str(chat_id), "text": greeting}, timeout=15)
            if not api_ok(sent):
                detail = sent.get("description") or sent.get("message") or str(sent)
                set_group_error(bot_id, chat_id, detail)
                log.warning("Member-growth welcome rejected bot=%s chat=%s: %s", bot_id, chat_id, detail)
            else:
                with db() as con:
                    con.execute("UPDATE groups SET last_welcome_at=? WHERE bot_id=? AND chat_id=?",
                                (time.time(), bot_id, str(chat_id)))
                log.info("Member-growth welcome sent bot=%s chat=%s added=%s", bot_id, chat_id, added)
    except Exception as exc:
        set_group_error(bot_id, chat_id, exc)
        log.warning("Member count check failed bot=%s chat=%s: %s", bot_id, chat_id, exc)


def process_message(bot_id, token, update, msg, chat_id):
    if not chat_id:
        return
    # Inspect all update/message fields before normal chat handling so system
    # notices are not treated as ordinary user messages.
    if process_welcome_message_event(bot_id, token, update, msg, chat_id):
        return
    category = discover_group(bot_id, token, chat_id, update, msg)
    message_id = msg.get("message_id")
    text = msg.get("text") or msg.get("caption") or ""

    # Fixed, read-only help message. This is handled before editable keyword rules.
    guide_command = str(text).strip().translate(str.maketrans({"ي":"ی","ك":"ک","‌":" "}))
    if category == "group" and guide_command in ("راهنما", "/راهنما"):
        guide_text = """⚡ راهنمای دستورات مدیریتی DARK BOT

با استفاده از دستورات مدیریتی می‌توانید بدون نیاز به ورود به پنل، اعضای گروه را مدیریت کنید.

📌 نحوه استفاده از دستورات

برای اجرای دستوراتی که نیاز به انتخاب کاربر دارند، کافی است روی پیام شخص موردنظر ریپلای کنید و دستور را ارسال کنید.

━━━━━━━━━━━━━━━━━━

🔴 ۱. اخراج کاربر (REM)

برای بیرون انداختن یک کاربر از گروه:

روش استفاده:
روی پیام کاربر ریپلای کنید و بنویسید:

"ریم"

نتیجه: کاربر موردنظر از گروه اخراج می‌شود.

━━━━━━━━━━━━━━━━━━

🔇 ۲. سکوت موقت (Mute)

برای جلوگیری از ارسال پیام توسط یک کاربر:

روش استفاده:

"سکوت 10"

روی پیام کاربر ریپلای کنید و دستور را ارسال کنید.

نتیجه: کاربر به مدت ۱۰ دقیقه امکان ارسال پیام نخواهد داشت.

مثال‌های دیگر:

"سکوت 5" ← سکوت به مدت ۵ دقیقه

"سکوت 30" ← سکوت به مدت ۳۰ دقیقه

"سکوت 60" ← سکوت به مدت ۶۰ دقیقه

━━━━━━━━━━━━━━━━━━

🔊 ۳. رفع سکوت (Unmute)

برای برداشتن محدودیت ارسال پیام:

روی پیام کاربر ریپلای کنید و بنویسید:

"رفع سکوت"

نتیجه: محدودیت سکوت کاربر برداشته می‌شود.

━━━━━━━━━━━━━━━━━━

🚫 ۴. مسدود کردن کاربر (Ban)

برای جلوگیری از حضور مجدد یک کاربر در گروه:

روی پیام کاربر ریپلای کنید و دستور مسدودسازی را ارسال کنید.

━━━━━━━━━━━━━━━━━━

✅ ۵. رفع مسدودیت (Unban)

برای خارج کردن کاربر از لیست مسدودشدگان و اجازه ورود مجدد به گروه:

از دستور رفع مسدودیت استفاده کنید.

━━━━━━━━━━━━━━━━━━
━━━━━━━━━━━━━━━━━━

🗑️ ۶. حذف پیام (Delete)

برای حذف پیام‌های اضافی یا نامناسب در گروه:

برای حذف پیام دستور زیر را بفرستید کلمه حذف + تعداد مثلا:

"حذف ۱۰"

نتیجه: ده تا پیام اخیر پاک میشه

━━━━━━━━━━━━━━━━━━



🎙️ ۷. ساخت ویس (Text to Voice)

با استفاده از این قابلیت می‌توانید متن دلخواه خود را به پیام صوتی تبدیل کنید.

روش استفاده:

"تبدیل : سلام خوبی؟"

نتیجه: ربات متن واردشده را به ویس تبدیل کرده و در گروه ارسال می‌کند.

━━━━━━━━━━━━━━━━━━

💎 DARK BOT | مدیریت حرفه‌ای گروه‌های روبیکا

پشتیبانی: @Aryanhaa

⚠️ نکات مهم

• دستورات مدیریتی فقط برای مدیران مجاز قابل اجرا هستند.
• برای دستورات مربوط به کاربران، باید روی پیام شخص موردنظر ریپلای کنید.
• مدت سکوت بر اساس عدد واردشده محاسبه می‌شود.
• ربات برای اجرای دستورات باید دسترسی مدیریتی لازم را داشته باشد.
• استفاده از دستورات بدون داشتن مجوز مدیریتی امکان‌پذیر نیست.

━━━━━━━━━━━━━━━━━━

💎 DARK BOT
مدیریت حرفه‌ای و هوشمند گروه‌های روبیکا
پشتیبانی: @Aryanhaa"""
        api(token, "sendMessage", {"chat_id": chat_id, "text": guide_text})
        return

    # Text-to-speech: "تبدیل : متن" -> Persian voice message.
    tts_match = re.fullmatch(r"تبدیل\s*[:：]\s*(.+)", str(text).strip(), flags=re.DOTALL)
    if tts_match:
        spoken_text = tts_match.group(1).strip()
        if not spoken_text:
            api(token, "sendMessage", {"chat_id": chat_id, "text": "بعد از «تبدیل :» متن موردنظرت رو بنویس."})
            return
        if len(spoken_text) > 500:
            api(token, "sendMessage", {"chat_id": chat_id, "text": "متن برای تبدیل به ویس طولانیه؛ حداکثر ۵۰۰ کاراکتر بفرست."})
            return
        voice_path = None
        try:
            with tempfile.NamedTemporaryFile(prefix="darkbot_tts_", suffix=".mp3", delete=False) as audio_file:
                voice_path = audio_file.name
            async def create_persian_voice():
                communicate = edge_tts.Communicate(spoken_text, "fa-IR-DilaraNeural")
                await communicate.save(voice_path)
            asyncio.run(create_persian_voice())
            # Rubika Bot API v3 uploads media in two steps:
            # requestSendFile(type="Voice") -> multipart upload -> sendFile(file_id).
            upload_request = api(token, "requestSendFile", {"type": "Voice"}, timeout=30)
            if not api_ok(upload_request):
                raise RuntimeError("requestSendFile: " + str(upload_request))
            upload_data = upload_request.get("data") if isinstance(upload_request.get("data"), dict) else upload_request
            upload_url = upload_data.get("upload_url")
            if not upload_url:
                raise RuntimeError("روبیکا آدرس آپلود ویس را برنگرداند: " + str(upload_request))
            with open(voice_path, "rb") as audio_handle:
                upload_response = requests.post(
                    upload_url,
                    files={"file": (os.path.basename(voice_path), audio_handle, "audio/mpeg")},
                    timeout=45
                )
            upload_response.raise_for_status()
            upload_result = upload_response.json()
            if not isinstance(upload_result, dict) or str(upload_result.get("status", "OK")).upper() != "OK":
                raise RuntimeError("آپلود فایل صوتی ناموفق بود: " + str(upload_result))
            upload_data = upload_result.get("data") if isinstance(upload_result.get("data"), dict) else upload_result
            file_id = upload_data.get("file_id")
            if not file_id:
                raise RuntimeError("روبیکا file_id ویس را برنگرداند: " + str(upload_result))
            send_payload = {"chat_id": chat_id, "file_id": file_id}
            if message_id:
                send_payload["reply_to_message_id"] = str(message_id)
            sent = api(token, "sendFile", send_payload, timeout=45)
            if not api_ok(sent):
                detail = sent.get("description") or sent.get("message") or sent.get("status_det") or str(sent)
                set_group_error(bot_id, chat_id, detail)
                api(token, "sendMessage", {"chat_id": chat_id, "text": "ویس ساخته و آپلود شد، اما ارسال آن ناموفق بود: " + str(detail)[:180]})
        except Exception as exc:
            set_group_error(bot_id, chat_id, exc)
            log.exception("Text-to-speech failed")
            try:
                api(token, "sendMessage", {"chat_id": chat_id, "text": "تبدیل متن به ویس ناموفق بود. خطا: " + str(exc)[:160]})
            except Exception:
                pass
        finally:
            if voice_path:
                try: os.remove(voice_path)
                except OSError: pass
        return
    if category == "group" and message_id:
        try:
            with db() as con:
                con.execute("""INSERT OR IGNORE INTO message_history(bot_id,chat_id,message_id,created_at)
                    VALUES(?,?,?,?)""", (bot_id,chat_id,str(message_id),time.time()))
                con.execute("DELETE FROM message_history WHERE bot_id=? AND chat_id=? AND created_at<?",
                            (bot_id,chat_id,time.time()-7*86400))
        except Exception:
            log.exception("Could not cache group message for delete command")

    # Cache recent message authors because Rubika often sends only the
    # reply_to_message_id field, not the full replied-to message object.
    if category == "group" and message_id:
        current_author = (msg.get("author_object") or msg.get("sender")
                          or msg.get("author") or msg.get("from") or {})
        if not isinstance(current_author, dict):
            current_author = {}
        current_user_id = (msg.get("sender_id") or msg.get("user_id") or msg.get("author_id")
                           or current_author.get("user_id") or current_author.get("id")
                           or current_author.get("user_guid") or "")
        current_name = (current_author.get("first_name") or current_author.get("name")
                        or current_author.get("username") or msg.get("sender_name")
                        or msg.get("author_name") or str(current_user_id or "عضو"))
        if current_user_id:
            try:
                with db() as con:
                    con.execute("""INSERT INTO message_authors(bot_id,chat_id,message_id,user_id,display_name,created_at)
                        VALUES(?,?,?,?,?,?) ON CONFLICT(bot_id,chat_id,message_id) DO UPDATE SET
                        user_id=excluded.user_id,display_name=excluded.display_name,created_at=excluded.created_at""",
                        (bot_id,chat_id,str(message_id),str(current_user_id),str(current_name),time.time()))
                    con.execute("DELETE FROM message_authors WHERE bot_id=? AND chat_id=? AND created_at<?",
                                (bot_id,chat_id,time.time()-7*24*60*60))
            except Exception:
                log.exception("Could not cache message author")

    if category == "group" and not update.get("updated_message"):
        author = msg.get("author_object") or msg.get("sender") or msg.get("author") or msg.get("from") or {}
        if not isinstance(author, dict): author = {}
        uid = str(msg.get("sender_id") or msg.get("user_id") or msg.get("author_id")
                  or author.get("user_id") or author.get("id") or author.get("user_guid") or "")
        if uid:
            now = time.time()
            display_name = " ".join(str(author.get(k) or "") for k in ("first_name", "last_name")).strip()
            display_name = display_name or str(author.get("name") or msg.get("sender_name") or msg.get("author_name") or uid)
            username = str(author.get("username") or author.get("user_name") or "").strip().lstrip("@")
            with db() as con:
                con.execute("""INSERT INTO member_stats(bot_id,chat_id,user_id,display_name,username,message_count,points,last_message_at,burst_count)
 VALUES(?,?,?,?,?,1,(SELECT points_enabled FROM groups WHERE bot_id=? AND chat_id=?),?,1)
 ON CONFLICT(bot_id,chat_id,user_id) DO UPDATE SET
 display_name=CASE WHEN excluded.display_name<>'' THEN excluded.display_name ELSE member_stats.display_name END,
 username=CASE WHEN excluded.username<>'' THEN excluded.username ELSE member_stats.username END,
 message_count=message_count+1,points=points+excluded.points,
 burst_count=CASE WHEN ?-last_message_at<=5 THEN burst_count+1 ELSE 1 END,last_message_at=?""",
                            (bot_id,chat_id,uid,display_name,username,bot_id,chat_id,now,now,now))
    # Reply-based moderation commands, restricted to verified group admins.
    if category == "group":
        command_text = str(text).strip()
        reply_obj = (msg.get("reply_to_message") or msg.get("replied_to_message")
                     or msg.get("reply_message") or msg.get("reply_to") or {})
        if not isinstance(reply_obj, dict): reply_obj = {}
        target_author = (reply_obj.get("author_object") or reply_obj.get("sender")
                         or reply_obj.get("author") or reply_obj.get("from") or {})
        if not isinstance(target_author, dict): target_author = {}
        target_id = (reply_obj.get("sender_id") or reply_obj.get("user_id")
                     or reply_obj.get("author_id") or reply_obj.get("user_guid")
                     or target_author.get("user_id") or target_author.get("id")
                     or target_author.get("user_guid"))
        target_name = (target_author.get("first_name") or target_author.get("name")
                       or target_author.get("username") or reply_obj.get("sender_name") or "")
        reply_message_id = (msg.get("reply_to_message_id") or msg.get("reply_message_id")
                            or msg.get("reply_to_id") or reply_obj.get("message_id"))
        if not target_id and reply_message_id:
            with db() as con:
                cached = con.execute("""SELECT user_id,display_name FROM message_authors
                    WHERE bot_id=? AND chat_id=? AND message_id=?""",
                    (bot_id,chat_id,str(reply_message_id))).fetchone()
            if cached:
                target_id = cached["user_id"]
                target_name = target_name or cached["display_name"]
        target_name = target_name or str(target_id or "")
        command = " ".join(command_text.replace("ي", "ی").replace("ك", "ک").replace("آمار‌", "آمار").split())
        if command in ("پین", "سنجاق"):
            caller = str(msg.get("sender_id") or msg.get("user_id") or msg.get("author_id") or "")
            if not is_group_admin(bot_id, token, chat_id, caller):
                answer_text = "این دستور فقط برای ادمین‌ها و مالک گروه فعاله."
            elif not reply_message_id:
                answer_text = "روی پیام مورد نظر ریپلای کن و بنویس «پین»."
            else:
                try:
                    result = api(token, "pinChatMessage", {"chat_id": chat_id, "message_id": str(reply_message_id)})
                    if api_ok(result):
                        answer_text = "📌 پیام سنجاق شد."
                    elif result.get("dev_message") == "Invalid Method":
                        log.warning("pinChatMessage not available for bots: %s", result)
                        answer_text = "روبیکا فعلاً امکان سنجاق کردن پیام را به ربات‌ها نمی‌دهد."
                    else:
                        log.warning("pinChatMessage failed: %s", result)
                        answer_text = "سنجاق نشد. دسترسی ادمین ربات را بررسی کن."
                except Exception as exc:
                    log.warning("pinChatMessage error: %s", exc)
                    answer_text = "سنجاق نشد. دسترسی ادمین ربات را بررسی کن."
            api(token, "sendMessage", {"chat_id": chat_id, "text": answer_text, "reply_to_message_id": str(message_id or "")})
            return
        delete_match = re.fullmatch(r"حذف\s+([0-9۰-۹٠-٩]+)", command)
        if delete_match:
            caller = msg.get("sender_id") or msg.get("user_id") or msg.get("author_id")
            caller_obj = msg.get("author_object") or msg.get("sender") or msg.get("author") or msg.get("from") or {}
            if not caller and isinstance(caller_obj, dict):
                caller = caller_obj.get("user_id") or caller_obj.get("id") or caller_obj.get("user_guid")
            if not is_group_admin(bot_id, token, chat_id, str(caller or "")):
                api(token, "sendMessage", {"chat_id":chat_id,"text":"این دستور فقط برای ادمین‌ها و مالک گروه فعاله.","reply_to_message_id":str(message_id or "")})
                return
            digits = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
            count = int(delete_match.group(1).translate(digits))
            if count < 1 or count > 100:
                api(token, "sendMessage", {"chat_id":chat_id,"text":"تعداد حذف باید بین ۱ تا ۱۰۰ پیام باشه.","reply_to_message_id":str(message_id or "")})
                return
            with db() as con:
                rows = con.execute("""SELECT message_id FROM message_history
                    WHERE bot_id=? AND chat_id=? ORDER BY created_at DESC, rowid DESC LIMIT ?""",
                    (bot_id,chat_id,count)).fetchall()
            if not rows:
                api(token, "sendMessage", {"chat_id":chat_id,"text":"پیامی برای حذف پیدا نشد.","reply_to_message_id":str(message_id or "")})
                return
            deleted = 0
            failed = 0
            for row in rows:
                try:
                    result = api(token, "deleteMessage", {"chat_id":chat_id,"message_id":str(row["message_id"])}, timeout=10)
                    if api_ok(result) or result.get("data") is True or result.get("result") is True:
                        deleted += 1
                    else:
                        failed += 1
                        log.warning("deleteMessage failed chat=%s message=%s result=%s",chat_id,row["message_id"],result)
                except Exception as exc:
                    failed += 1
                    log.warning("deleteMessage exception chat=%s message=%s error=%s",chat_id,row["message_id"],exc)
            api(token, "sendMessage", {"chat_id":chat_id,"text":f"🧹 حذف انجام شد: {deleted} پیام پاک شد." + (f"\\n⚠️ حذف {failed} پیام ناموفق بود." if failed else "")})
            return
        if command in STATS_COMMANDS:
            me = str(msg.get("sender_id") or msg.get("user_id") or msg.get("author_id") or "")
            try:
                stats_output = stats_reply(bot_id, token, chat_id, command, me, str(target_id or ""))
                stats_text, stats_metadata = stats_output if isinstance(stats_output, tuple) else (stats_output, None)
                payload = {"chat_id": chat_id, "reply_to_message_id": str(message_id), "text": stats_text}
                if stats_metadata:
                    payload["metadata"] = stats_metadata
                result = api(token, "sendMessage", payload)
                if not api_ok(result):
                    set_group_error(bot_id, chat_id, result)
            except Exception as exc:
                set_group_error(bot_id, chat_id, exc)
                log.exception("Stats command failed")
            return
        # Remove the replied-to member from the group (admin/owner only).
        if command_text.replace("ي", "ی").replace("ك", "ک").strip() == "ریم":
            caller = msg.get("sender_id") or msg.get("user_id") or msg.get("author_id")
            caller_obj = msg.get("author_object") or msg.get("sender") or msg.get("author") or msg.get("from") or {}
            if not caller and isinstance(caller_obj, dict):
                caller = caller_obj.get("user_id") or caller_obj.get("id") or caller_obj.get("user_guid")
            if not is_group_admin(bot_id, token, chat_id, str(caller or "")):
                api(token, "sendMessage", {"chat_id":chat_id,"text":"این دستور فقط برای ادمین‌ها و مالک گروه فعاله.","reply_to_message_id":str(message_id or "")})
                return
            if not target_id or not reply_message_id:
                api(token, "sendMessage", {"chat_id":chat_id,"text":"برای اجرای دستور ریم، روی پیام کاربر ریپلای کن.","reply_to_message_id":str(message_id or "")})
                return
            if str(target_id).strip() == BOT_SUPERADMIN_ID:
                api(token, "sendMessage", {"chat_id":chat_id,"text":"🛡️ ادمین اصلی ربات قابل حذف یا محدود کردن نیست.","reply_to_message_id":str(message_id or "")})
                return
            try:
                result = api(token, "banChatMember", {"chat_id":chat_id,"user_id":str(target_id)}, timeout=15)
                if api_ok(result) or result.get("data") is True or result.get("result") is True:
                    answer = "⛔ کاربر از گروه حذف شد."
                else:
                    detail = result.get("description") or result.get("dev_message") or result.get("message") or str(result)
                    answer = "حذف کاربر ناموفق بود: " + str(detail)[:180]
                    set_group_error(bot_id, chat_id, detail)
                payload = user_profile_payload(answer, target_id)
                payload.update({"chat_id":chat_id,"reply_to_message_id":str(reply_message_id)})
                api(token, "sendMessage", payload)
            except Exception as exc:
                set_group_error(bot_id, chat_id, exc)
                payload = user_profile_payload("حذف کاربر انجام نشد: "+str(exc)[:150], target_id)
                payload.update({"chat_id":chat_id,"reply_to_message_id":str(reply_message_id)})
                api(token, "sendMessage", payload)
            return

        mute_match = re.fullmatch(r"سکوت\s+(\d+)\s*(دقیقه|ساعت)?", command_text)
        normalized_command = command_text.replace("ي", "ی").replace("ك", "ک").strip()
        action = ("warn" if normalized_command == "اخطار" else
                  "clear_warnings" if normalized_command in ("حذف اخطار", "پاک کردن اخطار", "صفر کردن اخطار") else
                  "unmute" if normalized_command in ("رفع سکوت", "آزاد") else
                  "mute" if mute_match else "")
        if action:
            if not target_id:
                api(token, "sendMessage", {"chat_id":chat_id,"text":"برای اجرای دستور، روی پیام عضو ریپلای کن."})
                return
            if str(target_id).strip() == BOT_SUPERADMIN_ID:
                api(token, "sendMessage", {"chat_id":chat_id,"text":"🛡️ ادمین اصلی ربات قابل اخطار، سکوت یا محدود کردن نیست."})
                return
            caller = msg.get("sender_id") or msg.get("user_id") or msg.get("author_id")
            caller_obj = msg.get("author_object") or msg.get("sender") or {}
            if not caller and isinstance(caller_obj, dict): caller = caller_obj.get("user_id") or caller_obj.get("id")
            if not is_group_admin(bot_id, token, chat_id, str(caller or "")):
                api(token, "sendMessage", {"chat_id":chat_id,"text":"این دستور فقط برای ادمین‌های گروه فعاله."})
                return
            with db() as con:
                if action == "warn":
                    con.execute("INSERT INTO member_stats(bot_id,chat_id,user_id,display_name,warnings) VALUES(?,?,?,?,1) ON CONFLICT(bot_id,chat_id,user_id) DO UPDATE SET warnings=warnings+1,display_name=excluded.display_name",(bot_id,chat_id,str(target_id),str(target_name)))
                    count=con.execute("SELECT warnings FROM member_stats WHERE bot_id=? AND chat_id=? AND user_id=?",(bot_id,chat_id,str(target_id))).fetchone()["warnings"]
                    answer="⚠️ به "+str(target_name)+" اخطار داده شد. مجموع اخطارها: "+str(count)
                elif action == "clear_warnings":
                    con.execute("UPDATE member_stats SET warnings=0 WHERE bot_id=? AND chat_id=? AND user_id=?",(bot_id,chat_id,str(target_id)))
                    answer="✅ تمام اخطارهای "+str(target_name)+" پاک شد."
                elif action == "mute":
                    minutes=int(mute_match.group(1))
                    if mute_match.group(2) == "ساعت": minutes *= 60
                    if minutes < 1 or minutes > 43200:
                        api(token,"sendMessage",{"chat_id":chat_id,"text":"مدت سکوت باید بین ۱ دقیقه تا ۳۰ روز باشه."})
                        return
                    con.execute("INSERT INTO member_stats(bot_id,chat_id,user_id,display_name,muted_until) VALUES(?,?,?,?,?) ON CONFLICT(bot_id,chat_id,user_id) DO UPDATE SET muted_until=excluded.muted_until,display_name=excluded.display_name",(bot_id,chat_id,str(target_id),str(target_name),time.time()+minutes*60))
                    answer="🔇 "+str(target_name)+" به مدت "+str(minutes)+" دقیقه سکوت شد."
                else:
                    con.execute("UPDATE member_stats SET muted_until=0 WHERE bot_id=? AND chat_id=? AND user_id=?",(bot_id,chat_id,str(target_id)))
                    answer="🔊 سکوت "+str(target_name)+" برداشته شد."
            # Keep the established moderation wording; only attach it as a reply.
            if action == "warn":
                notice = answer
                if count >= 3:
                    try:
                        kicked = api(token, "banChatMember", {"chat_id": chat_id, "user_id": str(target_id)}, timeout=15)
                        if api_ok(kicked) or kicked.get("data") is True or kicked.get("result") is True:
                            notice += "\\n⛔ تعداد اخطارها به ۳ رسید؛ کاربر از گروه حذف شد."
                        else:
                            detail = kicked.get("description") or kicked.get("dev_message") or kicked.get("message") or str(kicked)
                            notice += "\\n⚠️ اخطار سوم ثبت شد، اما حذف کاربر ناموفق بود: " + str(detail)[:140]
                            set_group_error(bot_id, chat_id, detail)
                    except Exception as exc:
                        notice += "\\n⚠️ اخطار سوم ثبت شد، اما حذف کاربر ناموفق بود."
                        set_group_error(bot_id, chat_id, exc)
            else:
                notice = answer
            payload = user_profile_payload(notice, target_id)
            payload.update({"chat_id":chat_id,"reply_to_message_id":str(reply_message_id)})
            api(token,"sendMessage",payload)
            return


    # Experimental group voice-chat commands. These RPC methods are documented
    # by Rubika client libraries, but bot-token support may vary by server.
    voice_command = re.sub(r"\\s+", " ", str(text or "").strip()).casefold()
    if category == "group" and voice_command in ("کال", "شروع کال", "قطع کال", "قطع‌کال"):
        method = "createGroupVoiceChat" if voice_command in ("کال", "شروع کال") else "discardGroupVoiceChat"
        try:
            result = api(token, method, {"chat_guid": chat_id}, timeout=25)
            if api_ok(result):
                answer = "📞 ویس‌چت گروه شروع شد." if method == "createGroupVoiceChat" else "📴 درخواست پایان ویس‌چت ارسال شد."
            else:
                detail = result.get("description") or result.get("message") or result.get("status_det") or str(result)
                answer = "این قابلیت فعلاً از طریق توکن ربات روبیکا پشتیبانی نشد. جزئیات: " + str(detail)[:220]
                set_group_error(bot_id, chat_id, detail)
            api(token, "sendMessage", {"chat_id": chat_id, "text": answer})
        except Exception as exc:
            set_group_error(bot_id, chat_id, exc)
            log.exception("Group voice chat command failed method=%s chat=%s", method, chat_id)
            try:
                api(token, "sendMessage", {"chat_id": chat_id,
                    "text": "اجرای دستور کال ناموفق بود؛ احتمالاً این متد با توکن ربات در دسترس نیست. خطا: " + str(exc)[:180]})
            except Exception:
                pass
        return

    # Fixed creator command, reserved from user-defined keyword rules.
    command_owner = str(text).strip().casefold()
    if command_owner in ("مالک", "سازنده", "سازنده کیه", "سازنده ربات", "مالک ربات"):
        sender_id = str(msg.get("sender_id") or msg.get("user_id") or msg.get("author_id") or "")
        sender_obj = msg.get("author_object") or msg.get("sender") or msg.get("author") or msg.get("from") or {}
        if not sender_id and isinstance(sender_obj, dict):
            sender_id = str(sender_obj.get("user_id") or sender_obj.get("id") or sender_obj.get("user_guid") or "")
        creator_label = "شما" if sender_id == BOT_SUPERADMIN_ID else "@Ar___ya__n"
        owner_name = ""
        owner_id = ""
        owner_username = ""
        if category == "group":
            with db() as con:
                saved_owner = con.execute("SELECT owner_id,owner_name,owner_username FROM groups WHERE bot_id=? AND chat_id=?",(bot_id,chat_id)).fetchone()
            if saved_owner:
                owner_id = saved_owner["owner_id"] or ""
                owner_name = saved_owner["owner_name"] or ""
                owner_username = saved_owner["owner_username"] or ""
            try:
                info = api(token, "getChat", {"chat_id": chat_id}, timeout=10)
                data = info.get("data") or {}
                chat_data = data.get("chat") if isinstance(data, dict) else {}
                if not isinstance(chat_data, dict) or not chat_data:
                    chat_data = data if isinstance(data, dict) else {}
                # Rubika deployments may expose creator data under different names.
                sources = [chat_data, update, msg]
                for source in list(sources):
                    if isinstance(source, dict):
                        for key in ("owner", "creator", "group_owner", "owner_user", "creator_user", "admin"):
                            value = source.get(key)
                            if isinstance(value, dict): sources.append(value)
                id_keys = ("owner_id", "creator_id", "group_owner_id", "owner_user_id", "creator_user_id")
                name_keys = ("owner_name", "creator_name", "group_owner_name")
                for source in sources:
                    if not isinstance(source, dict): continue
                    owner_id = owner_id or str(next((source.get(k) for k in id_keys if source.get(k)), "") or "")
                    owner_username = owner_username or str(source.get("username") or source.get("owner_username") or "")
                    owner_name = owner_name or str(next((source.get(k) for k in name_keys if source.get(k)), "") or "")
                    if source.get("is_creator") or str(source.get("status", "")).lower() in ("creator", "owner"):
                        owner_id = owner_id or str(source.get("user_id") or source.get("id") or "")
                        owner_name = owner_name or str(source.get("first_name") or source.get("name") or "")
                if not owner_name:
                    owner_name = owner_username or owner_id
                log.info("Owner lookup chat=%s found_id=%s found_username=%s chat_fields=%s",
                         chat_id, bool(owner_id), bool(owner_username), sorted(chat_data.keys()) if isinstance(chat_data, dict) else [])
            except Exception as exc:
                log.warning("Could not identify group owner for %s: %s", chat_id, exc)
        response = "سازنده ربات : " + creator_label
        if category == "group":
            response += "\nمالک گروه : " + (owner_name or owner_username or owner_id or "شناسایی نشد")
            if owner_username:
                response += " · https://rubika.ir/" + owner_username.lstrip("@")
        payload = {"chat_id": chat_id, "text": response}
        try:
            result = api(token, "sendMessage", payload)
            if not api_ok(result):
                set_group_error(bot_id, chat_id, result.get("description") or result.get("message") or str(result))
        except Exception as exc:
            set_group_error(bot_id, chat_id, exc)
            log.exception("Owner command reply failed")
        return

    # Exact-match custom keyword replies, separately configured per bot.
    if text:
        with db() as con:
            rule=con.execute("SELECT reply_text FROM bot_keywords WHERE bot_id=? AND LOWER(trigger_word)=LOWER(?)",
                             (bot_id,str(text).strip())).fetchone()
        if rule:
            try:
                result=api(token,"sendMessage",{"chat_id":chat_id,"text":rule["reply_text"]})
                if not api_ok(result):
                    set_group_error(bot_id,chat_id,result.get("description") or result.get("message") or str(result))
            except Exception as exc:
                set_group_error(bot_id,chat_id,exc)
                log.exception("Keyword reply failed")
            return

    # Private-chat auto replies are independently enabled for each user conversation.
    if category == "private":
        with db() as con:
            chat = con.execute(
                "SELECT auto_reply_enabled FROM groups WHERE bot_id=? AND chat_id=?",
                (bot_id, chat_id)).fetchone()
        if chat and chat["auto_reply_enabled"] and text and re.search(r"(سلام|درود)", str(text), re.IGNORECASE):
            try:
                result = api(token, "sendMessage", {"chat_id": chat_id, "text": "سلام! خوبی؟"})
                if not api_ok(result):
                    error = result.get("description") or result.get("message") or str(result)
                    set_group_error(bot_id, chat_id, error)
                    log.warning("Auto reply failed bot=%s chat=%s: %s", bot_id, chat_id, error)
                else:
                    log.info("Auto reply sent bot=%s chat=%s", bot_id, chat_id)
            except Exception as exc:
                set_group_error(bot_id, chat_id, exc)
                log.exception("Auto reply request failed")
        return

    # Group moderation, warning tracking and activity statistics.
    if category != "group":
        return
    sender = msg.get("sender_id") or msg.get("user_id") or msg.get("author_id")
    author = msg.get("author_object") or msg.get("sender") or {}
    if isinstance(author, dict):
        sender = sender or author.get("user_id") or author.get("id")
    sender = str(sender or "")
    display_name = ""
    if isinstance(author, dict):
        display_name = str(author.get("first_name") or author.get("name") or author.get("username") or "")
    if not display_name:
        display_name = str(msg.get("sender_name") or msg.get("author_name") or sender or "عضو")
    with db() as con:
        group = con.execute(
            """SELECT antilink_enabled,auto_reply_enabled,flood_enabled,
                      number_filter_enabled,mention_filter_enabled,warning_enabled,warning_limit,points_enabled,lock_enabled,
                      lock_start,lock_end,deleted_count FROM groups WHERE bot_id=? AND chat_id=?""",
            (bot_id, chat_id)).fetchone()
    if not group:
        return
    def remove_message(reason, warn=False):
        try:
            result = api(token, "deleteMessage", {"chat_id":chat_id,"message_id":str(message_id)})
            if api_ok(result):
                with db() as con:
                    con.execute("UPDATE groups SET deleted_count=deleted_count+1 WHERE bot_id=? AND chat_id=?",(bot_id,chat_id))
                if warn and sender and not is_group_admin(bot_id, token, chat_id, sender):
                    with db() as con:
                        con.execute("""INSERT INTO member_stats(bot_id,chat_id,user_id,display_name,warnings)
                            VALUES(?,?,?,?,1) ON CONFLICT(bot_id,chat_id,user_id) DO UPDATE SET
                            warnings=warnings+1,display_name=excluded.display_name""",(bot_id,chat_id,sender,display_name))
                        stat=con.execute("SELECT warnings FROM member_stats WHERE bot_id=? AND chat_id=? AND user_id=?",(bot_id,chat_id,sender)).fetchone()
                        count=int(stat["warnings"] if stat else 1)
                    limit=max(1,int(group["warning_limit"] or 3))
                    notice=f"⚠️ پیام شما به دلیل {reason} حذف شد.\nتعداد اخطار: {count} از {limit}"
                    if count >= limit:
                        try:
                            kicked=api(token,"banChatMember",{"chat_id":chat_id,"user_id":sender},timeout=15)
                            if api_ok(kicked) or kicked.get("data") is True or kicked.get("result") is True:
                                notice += "\n⛔ تعداد اخطارها تکمیل شد؛ از گروه اخراج شدی."
                            else:
                                detail=kicked.get("description") or kicked.get("message") or str(kicked)
                                notice += "\n⚠️ اخراج خودکار ناموفق بود؛ دسترسی مدیریتی ربات را بررسی کنید."
                                set_group_error(bot_id,chat_id,detail)
                        except Exception as exc:
                            notice += "\n⚠️ اخراج خودکار ناموفق بود؛ دسترسی مدیریتی ربات را بررسی کنید."
                            set_group_error(bot_id,chat_id,exc)
                    else:
                        notice += "\nلطفاً قوانین گروه را رعایت کنید."
                    # Keep the warning profile action consistent with group statistics.
                    profile_label = "مشاهده کاربر"
                    notice += f"\n👤 {profile_label}\nID:\n{sender}"
                    warning_payload = {"chat_id":chat_id,"text":notice}
                    warning_payload["metadata"] = mention_metadata(notice, [(profile_label, sender)])
                    api(token,"sendMessage",warning_payload)
                return True
        except Exception as exc:
            set_group_error(bot_id,chat_id,exc)
            log.exception("Moderation delete failed")
        return False

    if sender:
        now=time.time()
        with db() as con:
            stat=con.execute("SELECT muted_until,burst_count FROM member_stats WHERE bot_id=? AND chat_id=? AND user_id=?",(bot_id,chat_id,sender)).fetchone()
        if stat and stat["muted_until"]>now:
            remove_message("سکوت موقت")
            return
        if group["flood_enabled"] and stat and stat["burst_count"]>=5:
            remove_message("ارسال پیام‌های پیاپی",warn=bool(group["warning_enabled"]))
            return
    if group["lock_enabled"]:
        from datetime import datetime
        current=datetime.now().strftime("%H:%M")
        start=group["lock_start"] or "23:00"; end=group["lock_end"] or "07:00"
        locked=(start<=current<end) if start<end else (current>=start or current<end)
        if locked:
            remove_message("قفل زمان‌بندی‌شده گروه")
            return
    if group["number_filter_enabled"] and re.search(r"(?<!\d)(?:\+?98|0)?9\d{9}(?!\d)",str(text)):
        if remove_message("ارسال شماره تلفن",warn=bool(group["warning_enabled"])): return
    if group["mention_filter_enabled"] and ("@" in str(text) or msg.get("mentioned_user_ids")):
        if remove_message("منشن کردن اعضا",warn=bool(group["warning_enabled"])): return

    if (group and group["auto_reply_enabled"] and text
            and re.search(r"(سلام|درود)", str(text), re.IGNORECASE)
            and str(text).strip() not in ("سلام! خوبی؟", "سلام خوبی؟")):
        try:
            result = api(token, "sendMessage", {"chat_id": chat_id, "text": "سلام! خوبی؟"})
            if not api_ok(result):
                error = result.get("description") or result.get("message") or str(result)
                set_group_error(bot_id, chat_id, error)
                log.warning("Group auto reply failed bot=%s chat=%s: %s", bot_id, chat_id, error)
            else:
                log.info("Group auto reply sent bot=%s chat=%s", bot_id, chat_id)
        except Exception as exc:
            set_group_error(bot_id, chat_id, exc)
            log.exception("Group auto reply request failed")

    # Search the public web for user-requested media, documents, apps and other resources.
    download_match = re.match(r"^(?:دانلود|جستجو|پیدا کن)\s*[:：]?\s*(.+)$", str(text or "").strip(), flags=re.DOTALL | re.IGNORECASE)
    if download_match:
        query = download_match.group(1).strip()
        try:
            from dark_search import search_web
            results = search_web(query, limit=5)
            if results:
                lines = ["🔎 نتایج جست‌وجو برای: " + query, ""]
                for number, item in enumerate(results, 1):
                    lines.append(f"{number}. {item['title']}\n{item['url']}")
                lines.append("")
                lines.append("برای فایل‌های دارای حق نشر، ربات لینک منبع مجاز را می‌فرستد و نسخه غیرمجاز را دانلود نمی‌کند.")
                answer_text = "\n".join(lines)[:3500]
            else:
                answer_text = "نتیجه مناسبی پیدا نکردم. عبارت دقیق‌تری امتحان کن."
            payload = {"chat_id":chat_id,"text":answer_text}
            if message_id: payload["reply_to_message_id"] = str(message_id)
            sent = api(token, "sendMessage", payload, timeout=30)
            if not api_ok(sent): raise RuntimeError("ارسال نتیجه جست‌وجو ناموفق بود: " + str(sent))
        except Exception as exc:
            set_group_error(bot_id, chat_id, "Web search: " + str(exc))
            log.exception("Web search failed bot=%s chat=%s", bot_id, chat_id)
            payload = {"chat_id":chat_id,"text":"فعلاً جست‌وجو در دسترس نیست؛ کمی بعد دوباره امتحان کن."}
            if message_id: payload["reply_to_message_id"] = str(message_id)
            api(token, "sendMessage", payload)
        return


    if not group or not message_id:
        return
    has_link=bool(LINK_RE.search(str(text)))
    ad_pattern=re.compile(r"(تبلیغ|تبليغ|عضوگیری|عضو گيري|فروش ویژه|فروش محصول|پیج ما|کانال ما|ثبت سفارش|برای خرید|جهت خرید|دایرکت بده|دایرکت دهید|ارسال پیام به آیدی|کد تخفیف)",re.IGNORECASE)
    is_ad=bool(ad_pattern.search(str(text)))
    if has_link and group["antilink_enabled"]:
        remove_message("ارسال لینک",warn=bool(group["warning_enabled"]))
        return
    if is_ad and group["warning_enabled"]:
        remove_message("تبلیغات",warn=True)
        return

def is_blocked(bot_id, chat_id, update):
    """Deleted groups stay ignored until the bot is added to them again."""
    with db() as con:
        if (update.get("event_data") or {}).get("type") == "BotJoined":
            con.execute("DELETE FROM blocked_chats WHERE bot_id=? AND chat_id=?", (bot_id, chat_id))
        return con.execute("SELECT 1 FROM blocked_chats WHERE bot_id=? AND chat_id=?",
                           (bot_id, chat_id)).fetchone() is not None

def worker_loop(bot_id, token, stop_event):
    with db() as con:
        row = con.execute("SELECT offset_id FROM bots WHERE id=?", (bot_id,)).fetchone()
    offset = row["offset_id"] if row else None
    log.info("Worker started for bot %s", bot_id)
    member_check_times = {}
    while not stop_event.is_set():
        try:
            with db() as con:
                owner=con.execute("SELECT u.is_active,u.subscription_end FROM bots b JOIN users u ON u.id=b.user_id WHERE b.id=?",(bot_id,)).fetchone()
            if not account_allowed(owner):
                with db() as con: con.execute("UPDATE bots SET enabled=0 WHERE id=?",(bot_id,))
                log.info("Worker stopped: account inactive/expired bot=%s",bot_id)
                break
            now = time.time()
            with db() as con:
                tracked_groups = con.execute("SELECT chat_id FROM groups WHERE bot_id=? AND LOWER(chat_type)='group' AND welcome_enabled=1", (bot_id,)).fetchall()
            for group_row in tracked_groups:
                group_chat_id = str(group_row["chat_id"])
                if now - member_check_times.get(group_chat_id, 0) >= 60:
                    check_group_member_growth(bot_id, token, group_chat_id)
                    member_check_times[group_chat_id] = now
            payload = {"limit": 100}
            if offset:
                payload["offset_id"] = str(offset)
            result = api(token, "getUpdates", payload, timeout=28)
            if not api_ok(result):
                set_bot_error(bot_id, result.get("description") or result.get("message") or str(result))
                stop_event.wait(6)
                continue
            updates, next_offset = extract_updates(result)
            if updates:
                log.info("getUpdates received %d update(s) for bot %s", len(updates), bot_id)
            for item in updates:
                update, msg, chat_id = parse_update(item)
                update_type = update.get("type", "unknown") if isinstance(update, dict) else "invalid"
                log.info("Incoming update bot=%s type=%s chat_id=%s has_message=%s",
                         bot_id, update_type, chat_id or "-", bool(msg))
                if chat_id and is_blocked(bot_id, chat_id, update):
                    continue
                if chat_id and (msg or update_type == "EventData"):
                    try:
                        if msg:
                            process_message(bot_id, token, update, msg, chat_id)
                        else:
                            process_event(bot_id, token, update, chat_id)
                    except Exception:
                        log.exception("Update processing failed")
                else:
                    log.warning("Ignored unsupported update bot=%s type=%s keys=%s",
                                bot_id, update_type,
                                list(update.keys()) if isinstance(update, dict) else type(item).__name__)
            with db() as con:
                con.execute("UPDATE bots SET last_seen=CURRENT_TIMESTAMP,last_error=NULL WHERE id=?", (bot_id,))
            if next_offset:
                offset = str(next_offset)
                with db() as con:
                    con.execute("UPDATE bots SET offset_id=? WHERE id=?", (offset, bot_id))
            stop_event.wait(1.2 if updates else 2.5)
        except Exception as exc:
            set_bot_error(bot_id, exc)
            log.exception("Polling failed for bot %s", bot_id)
            stop_event.wait(6)
    log.info("Worker stopped for bot %s", bot_id)

def start_worker(bot_id, token):
    with workers_lock:
        current = workers.get(bot_id)
        if current and current[0].is_alive():
            return
        stop = threading.Event()
        thread = threading.Thread(target=worker_loop, args=(bot_id, token, stop),
                                  daemon=True, name=f"darkbot-{bot_id}")
        workers[bot_id] = (stop, thread)
        thread.start()

def stop_worker(bot_id):
    with workers_lock:
        current = workers.pop(bot_id, None)
        if current:
            current[0].set()

def sync_workers():
    with db() as con:
        rows = con.execute("""SELECT b.id,b.token FROM bots b JOIN users u ON u.id=b.user_id WHERE b.enabled=1 AND u.is_active=1 AND (u.subscription_end IS NULL OR u.subscription_end>=?)""",(date.today().isoformat(),)).fetchall()
    for row in rows:
        start_worker(row["id"], row["token"])

def ensure_runtime():
    global _started
    if not _started:
        with workers_lock:
            if not _started:
                init_db()
                sync_workers()
                _started = True

@app.before_request
def runtime_start():
    ensure_runtime()

def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapper

@app.route("/")
def index():
    return redirect(url_for("dashboard") if session.get("user_id") else url_for("login"))

@app.route("/register", methods=["GET", "POST"])
def register():
    return redirect(url_for("support", reason="register"))

@app.route("/login", methods=["GET", "POST"])
def login():
    # A login page must always be shown as a logged-out page.
    if request.method == "GET":
        session.clear()
    if request.method == "POST":
        username, password = request.form.get("username", "").strip(), request.form.get("password", "")
        with db() as con:
            user = con.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if not user:
            return redirect(url_for("support", reason="missing"))
        elif not check_password_hash(user["password_hash"], password):
            return redirect(url_for("support", reason="wrong"))
        elif not user["is_active"]:
            return redirect(url_for("support", reason="disabled"))
        elif subscription_days(user) is not None and subscription_days(user) < 0:
            return redirect(url_for("support", reason="expired"))
        else:
            session.clear()
            session["user_id"], session["username"], session["is_admin"] = user["id"], user["username"], bool(user["is_admin"])
            return redirect(url_for("dashboard"))
    return render_template("auth.html", mode="login")

@app.route("/logout", methods=["GET", "POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))

@app.route("/support")
def support():
    reason = request.args.get("reason", "")
    messages = {
        "wrong": "رمز عبور واردشده اشتباه است. رمز را بررسی کنید یا برای راهنمایی با پشتیبانی پیام بدهید.",
        "expired": "تاریخ اشتراک این حساب به پایان رسیده است. برای تمدید اشتراک با پشتیبانی پیام بدهید.",
        "disabled": "این حساب توسط مدیر غیرفعال شده است. برای بررسی و فعال‌سازی دوباره با پشتیبانی پیام بدهید.",
        "missing": "این نام کاربری در سیستم وجود ندارد. برای ساخت حساب با پشتیبانی پیام بدهید.",
        "register": "ساخت حساب کاربری فقط توسط مدیر انجام می‌شود. برای درخواست ساخت حساب، در روبیکا به پشتیبانی پیام بدهید."
    }
    message = messages.get(reason, "برای هرگونه سؤال، خرید اشتراک یا فعال‌سازی حساب با پشتیبانی در ارتباط باشید.")
    page = """{% extends 'base.html' %}{% block content %}
    <section class="auth card">
      <div class="eyebrow">DARK BOT SUPPORT</div>
      <h1>پشتیبانی پیام بدین</h1>
      <p>برای هرگونه سؤال، خرید اشتراک یا فعال‌سازی اکانت به پشتیبانی پیام بدین.</p>
      <div class="alert error">{{message}}</div>
      <a class="btn primary" href="https://rubika.ir/Aryanhaa" target="_blank" rel="noopener">پیام به پشتیبانی در روبیکا</a>
      <p class="switch"><a href="/login">بازگشت به صفحه ورود</a></p>
    </section>{% endblock %}"""
    return render_template_string(page, message=message)

@app.route("/dashboard")
@login_required
def dashboard():
    with db() as con:
        account=con.execute("SELECT * FROM users WHERE id=?",(session["user_id"],)).fetchone()
        bots = con.execute("SELECT * FROM bots WHERE user_id=? ORDER BY id DESC",
                           (session["user_id"],)).fetchall()
        groups = con.execute("""SELECT g.*,b.name AS bot_name,b.enabled AS bot_enabled
            FROM groups g JOIN bots b ON b.id=g.bot_id
            WHERE b.user_id=? AND LOWER(g.chat_type)='group'
            ORDER BY g.last_seen DESC""", (session["user_id"],)).fetchall()
        keywords = con.execute("""SELECT k.*,b.name AS bot_name FROM bot_keywords k JOIN bots b ON b.id=k.bot_id WHERE b.user_id=? ORDER BY k.id DESC""",(session["user_id"],)).fetchall()
        private_chats = con.execute("""SELECT g.*,b.name AS bot_name,b.enabled AS bot_enabled
            FROM groups g JOIN bots b ON b.id=g.bot_id
            WHERE b.user_id=? AND LOWER(g.chat_type) IN ('user','bot','private')
            ORDER BY g.last_seen DESC""", (session["user_id"],)).fetchall()
    return render_template("dashboard.html", bots=bots, groups=groups, private_chats=private_chats, account=account, days_left=subscription_days(account), account_allowed=account_allowed(account))

@app.route("/bots/add", methods=["POST"])
@login_required
def add_bot():
    name = request.form.get("name", "ربات من").strip()[:60] or "ربات من"
    token = request.form.get("token", "").strip()
    if not token:
        flash("توکن ربات را وارد کن.", "error")
        return redirect(url_for("dashboard"))
    try:
        result = api(token, "getMe", {}, timeout=12)
        if not api_ok(result):
            flash("روبیکا توکن را تأیید نکرد: " + str(result.get("description") or result.get("message") or "خطای نامشخص"), "error")
            return redirect(url_for("dashboard"))
        bot_data = result.get("data") or result.get("bot") or {}
        if isinstance(bot_data, dict):
            name = name or bot_data.get("name") or "ربات من"
    except Exception as exc:
        flash("بررسی توکن ناموفق بود: " + str(exc)[:180], "error")
        return redirect(url_for("dashboard"))
    with db() as con:
        cur=con.execute("INSERT INTO bots(user_id,name,token) VALUES(?,?,?)", (session["user_id"], name, token))
        seed_bot_keywords(con, cur.lastrowid)
    flash("ربات با موفقیت اضافه شد. آن را در گروه ادمین کن و سپس روشن کن.", "success")
    return redirect(url_for("dashboard"))

@app.route("/keywords")
@login_required
def keywords_page():
    with db() as con:
        bots=con.execute("SELECT * FROM bots WHERE user_id=? ORDER BY id DESC",(session["user_id"],)).fetchall()
        for b in bots:
            count=con.execute("SELECT COUNT(*) FROM bot_keywords WHERE bot_id=?",(b["id"],)).fetchone()[0]
            if count == 0: seed_bot_keywords(con,b["id"])
        keywords=con.execute("""SELECT k.*,b.name AS bot_name FROM bot_keywords k
            JOIN bots b ON b.id=k.bot_id WHERE b.user_id=? ORDER BY k.id DESC""",
            (session["user_id"],)).fetchall()
    page = """{% extends 'base.html' %}{% block content %}
<div class="topline"><div><div class="eyebrow">AUTO REPLIES</div><h1>مدیریت <span>کلمات</span></h1><p>برای هر ربات ۵۰ کلمه آماده وجود دارد؛ کلمه‌ها و پاسخ‌ها را می‌توانی ویرایش یا حذف کنی.</p></div><a class="ghost" href="/dashboard">بازگشت به داشبورد</a></div>
{% for bot in bots %}<section class="card groups"><div class="eyebrow">BOT</div><h2>{{bot.name}}</h2>
<form method="post" action="/bots/{{bot.id}}/keywords/add" class="grid">
<div><label>کلمه ورودی</label><input name="trigger_word" required maxlength="80" placeholder="مثلاً خوبم"></div>
<div><label>پاسخ ربات</label><input name="reply_text" required maxlength="1000" placeholder="مثلاً شکر"></div>
<button class="primary">ذخیره کلمه</button></form>
{% set bot_rules = keywords|selectattr('bot_id','equalto',bot.id)|list %}
{% if bot_rules %}<div class="tablewrap"><table><thead><tr><th>کلمه</th><th>پاسخ</th><th>عملیات</th></tr></thead><tbody>
{% for k in bot_rules %}<tr><td colspan="3"><form method="post" action="/bots/{{bot.id}}/keywords/{{k.id}}/edit" class="grid"><input name="trigger_word" value="{{k.trigger_word}}" required maxlength="80"><input name="reply_text" value="{{k.reply_text}}" required maxlength="1000"><button class="primary">ذخیره ویرایش</button></form><form method="post" action="/bots/{{bot.id}}/keywords/{{k.id}}/delete" onsubmit="return confirm('این کلمه حذف شود؟')"><button class="delete">حذف</button></form></td></tr>{% endfor %}
</tbody></table></div>{% else %}<div class="empty">برای این ربات هنوز کلمه‌ای ثبت نشده است.</div>{% endif %}</section>
{% else %}<section class="card"><div class="empty">ابتدا از داشبورد یک ربات اضافه کن.</div></section>{% endfor %}
{% endblock %}"""
    return render_template_string(page,bots=bots,keywords=keywords)

@app.route("/bots/<int:bot_id>/keywords/add", methods=["POST"])
@login_required
def add_keyword(bot_id):
    trigger=request.form.get("trigger_word","").strip()
    reply=request.form.get("reply_text","").strip()
    with db() as con:
        bot=con.execute("SELECT id FROM bots WHERE id=? AND user_id=?",(bot_id,session["user_id"])).fetchone()
        if not bot: return "ربات پیدا نشد.",404
        if not trigger or not reply: flash("کلمه و پاسخ را وارد کن.","error")
        elif trigger.casefold()=="مالک": flash("کلمه «مالک» رزرو شده و قابل تغییر نیست.","error")
        else:
            try:
                con.execute("INSERT INTO bot_keywords(bot_id,trigger_word,reply_text) VALUES(?,?,?)",(bot_id,trigger,reply))
                flash("کلمه و پاسخ ذخیره شد.","success")
            except sqlite3.IntegrityError: flash("این کلمه قبلاً برای این ربات ثبت شده است.","error")
    return redirect(url_for("keywords_page"))

@app.route("/bots/<int:bot_id>/keywords/<int:keyword_id>/edit", methods=["POST"])
@login_required
def edit_keyword(bot_id, keyword_id):
    trigger=request.form.get("trigger_word","").strip()[:80]
    reply=request.form.get("reply_text","").strip()[:1000]
    with db() as con:
        bot=con.execute("SELECT id FROM bots WHERE id=? AND user_id=?",(bot_id,session["user_id"])).fetchone()
        if not bot: return "ربات پیدا نشد.",404
        rule=con.execute("SELECT id FROM bot_keywords WHERE id=? AND bot_id=?",(keyword_id,bot_id)).fetchone()
        if not rule: return "کلمه پیدا نشد.",404
        if not trigger or not reply: flash("کلمه و پاسخ را وارد کن.","error")
        elif trigger.casefold()=="مالک": flash("کلمه مالک رزرو شده است.","error")
        else:
            try:
                con.execute("UPDATE bot_keywords SET trigger_word=?,reply_text=? WHERE id=? AND bot_id=?",(trigger,reply,keyword_id,bot_id))
                flash("کلمه و پاسخ ویرایش شد.","success")
            except sqlite3.IntegrityError: flash("این کلمه قبلاً ثبت شده است.","error")
    return redirect(url_for("keywords_page"))

@app.route("/bots/<int:bot_id>/keywords/<int:keyword_id>/delete", methods=["POST"])
@login_required
def delete_keyword(bot_id,keyword_id):
    with db() as con:
        cur=con.execute("DELETE FROM bot_keywords WHERE id=? AND bot_id=? AND bot_id IN (SELECT id FROM bots WHERE user_id=?)",(keyword_id,bot_id,session["user_id"]))
        if not cur.rowcount: return "کلمه پیدا نشد.",404
    flash("کلمه حذف شد.","success")
    return redirect(url_for("keywords_page"))

@app.route("/bots/<int:bot_id>/toggle", methods=["POST"])
@login_required
def toggle_bot(bot_id):
    with db() as con:
        bot = con.execute("SELECT * FROM bots WHERE id=? AND user_id=?",
                          (bot_id, session["user_id"])).fetchone()
        if not bot:
            return "ربات پیدا نشد.", 404
        owner=con.execute("SELECT * FROM users WHERE id=?",(session["user_id"],)).fetchone()
        if not account_allowed(owner):
            flash("حساب غیرفعال است یا اشتراک آن به پایان رسیده.","error")
            return redirect(url_for("dashboard"))
        enabled = 0 if bot["enabled"] else 1
        con.execute("UPDATE bots SET enabled=?,last_error=NULL WHERE id=?", (enabled, bot_id))
    if enabled:
        start_worker(bot_id, bot["token"])
        flash("ربات روشن شد؛ گروه‌ها پس از دریافت اولین پیام/رویداد شناسایی می‌شوند.", "success")
    else:
        stop_worker(bot_id)
        flash("ربات خاموش شد.", "success")
    return redirect(url_for("dashboard"))

@app.route("/groups/<int:group_id>/toggle", methods=["POST"])
@login_required
def toggle_group(group_id):
    with db() as con:
        group = con.execute("""SELECT g.*,b.token,b.enabled AS bot_enabled FROM groups g
            JOIN bots b ON b.id=g.bot_id WHERE g.id=? AND b.user_id=? AND LOWER(g.chat_type)='group'""",
            (group_id, session["user_id"])).fetchone()
    if not group:
        return "گروه پیدا نشد.", 404
    if not group["bot_enabled"]:
        flash("ابتدا خود ربات را روشن کن.", "error")
        return redirect(url_for("dashboard"))
    enabled = not bool(group["antilink_enabled"])
    if enabled:
        notice = "✅ سیستم ضد لینک DARK BOT با موفقیت فعال شد. از این لحظه ارسال لینک در این گروه ممنوع است."
        try:
            result = api(group["token"], "sendMessage", {"chat_id": group["chat_id"], "text": notice})
            if not api_ok(result):
                flash("ارسال پیام فعال‌سازی ناموفق بود: " + str(result.get("description") or result.get("message") or result), "error")
                return redirect(url_for("dashboard"))
        except Exception as exc:
            flash("ارسال پیام فعال‌سازی ناموفق بود: " + str(exc)[:180], "error")
            return redirect(url_for("dashboard"))
    with db() as con:
        con.execute("UPDATE groups SET antilink_enabled=?,last_error=NULL WHERE id=?",
                    (int(enabled), group_id))
    flash("ضد لینک برای این گروه فعال شد." if enabled else "ضد لینک این گروه خاموش شد.", "success")
    return redirect(url_for("dashboard"))

@app.route("/groups/<int:group_id>/welcome/toggle", methods=["POST"])
@login_required
def toggle_group_welcome(group_id):
    with db() as con:
        group = con.execute("""SELECT g.*,b.enabled AS bot_enabled,b.token AS bot_token FROM groups g
            JOIN bots b ON b.id=g.bot_id
            WHERE g.id=? AND b.user_id=? AND LOWER(g.chat_type)='group'""",
            (group_id, session["user_id"])).fetchone()
        if not group:
            return "گروه پیدا نشد.", 404
        if not group["bot_enabled"]:
            flash("ابتدا خود ربات را روشن کن.", "error")
            return redirect(url_for("chat_view", chat_id=group_id))
        enabled = not bool(group["welcome_enabled"])
        baseline = None
        if enabled:
            try:
                baseline = get_group_member_count(group["bot_token"], group["chat_id"])
            except Exception as exc:
                log.warning("Could not establish welcome baseline for group %s: %s", group["chat_id"], exc)
        con.execute("UPDATE groups SET welcome_enabled=?,member_count=COALESCE(?,member_count),members_checked_at=?,last_error=NULL WHERE id=?",
                    (int(enabled), baseline, time.time(), group_id))
    flash("خوش‌آمدگویی خودکار فعال شد." if enabled else "خوش‌آمدگویی خودکار خاموش شد.", "success")
    return redirect(url_for("chat_view", chat_id=group_id))


@app.route("/groups/<int:group_id>/auto-reply/toggle", methods=["POST"])
@login_required
def toggle_group_auto_reply(group_id):
    with db() as con:
        group = con.execute("""SELECT g.*,b.enabled AS bot_enabled FROM groups g
            JOIN bots b ON b.id=g.bot_id
            WHERE g.id=? AND b.user_id=? AND LOWER(g.chat_type)='group'""",
            (group_id, session["user_id"])).fetchone()
        if not group:
            return "گروه پیدا نشد.", 404
        if not group["bot_enabled"]:
            flash("ابتدا خود ربات را روشن کن.", "error")
            return redirect(url_for("dashboard"))
        enabled = not bool(group["auto_reply_enabled"])
        con.execute("UPDATE groups SET auto_reply_enabled=?,last_error=NULL WHERE id=?",
                    (int(enabled), group_id))
    flash("پاسخ‌گویی خودکار گروه فعال شد." if enabled else "پاسخ‌گویی خودکار گروه خاموش شد.", "success")
    return redirect(url_for("dashboard"))


@app.route("/chats/<int:chat_id>/auto-reply/toggle", methods=["POST"])
@login_required
def toggle_auto_reply(chat_id):
    with db() as con:
        chat = con.execute("""SELECT g.*,b.enabled AS bot_enabled FROM groups g
            JOIN bots b ON b.id=g.bot_id
            WHERE g.id=? AND b.user_id=? AND LOWER(g.chat_type) IN ('user','bot','private')""",
            (chat_id, session["user_id"])).fetchone()
        if not chat:
            return "گفتگوی خصوصی پیدا نشد.", 404
        if not chat["bot_enabled"]:
            flash("ابتدا خود ربات را روشن کن.", "error")
            return redirect(url_for("dashboard"))
        enabled = not bool(chat["auto_reply_enabled"])
        con.execute("UPDATE groups SET auto_reply_enabled=?,last_error=NULL WHERE id=?",
                    (int(enabled), chat_id))
    flash("پاسخ‌گویی خودکار فعال شد." if enabled else "پاسخ‌گویی خودکار خاموش شد.", "success")
    return redirect(url_for("dashboard"))


@app.route("/groups/<int:group_id>/features", methods=["POST"])
@login_required
def save_group_features(group_id):
    keys=("flood_enabled","number_filter_enabled","mention_filter_enabled","warning_enabled","points_enabled","lock_enabled")
    values={k:int(request.form.get(k)=="1") for k in keys}
    start=request.form.get("lock_start","23:00"); end=request.form.get("lock_end","07:00")
    import re as _re
    if not _re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d",start) or not _re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d",end):
        flash("ساعت قفل معتبر نیست.","error"); return redirect(url_for("chat_view",chat_id=group_id))
    with db() as con:
        g=con.execute("SELECT g.id FROM groups g JOIN bots b ON b.id=g.bot_id WHERE g.id=? AND b.user_id=? AND LOWER(g.chat_type)='group'",(group_id,session["user_id"])).fetchone()
        if not g: return "گروه پیدا نشد",404
        con.execute("""UPDATE groups SET flood_enabled=?,number_filter_enabled=?,mention_filter_enabled=?,
            warning_enabled=?,points_enabled=?,lock_enabled=?,lock_start=?,lock_end=?
            WHERE id=?""",tuple(values[k] for k in keys)+(start,end,group_id))
    flash("تنظیمات قابلیت‌های گروه ذخیره شد.","success")
    return redirect(url_for("chat_view",chat_id=group_id))

@app.route("/groups/<int:group_id>/moderate", methods=["POST"])
@login_required
def moderate_group_member(group_id):
    action = request.form.get("action", "").strip()
    target_id = request.form.get("target_id", "").strip()[:150]
    display_name = request.form.get("display_name", "").strip()[:100] or target_id
    if not target_id or action not in ("warn", "mute", "unmute"):
        flash("اطلاعات عملیات معتبر نیست.", "error")
        return redirect(url_for("chat_view", chat_id=group_id))
    with db() as con:
        chat = con.execute("SELECT g.*,b.token,b.enabled AS bot_enabled FROM groups g JOIN bots b ON b.id=g.bot_id WHERE g.id=? AND b.user_id=? AND LOWER(g.chat_type)=?", (group_id, session["user_id"], "group")).fetchone()
        if not chat: return "گروه پیدا نشد.", 404
        if not chat["bot_enabled"]:
            flash("ابتدا ربات را روشن کن.", "error")
            return redirect(url_for("chat_view", chat_id=group_id))
        if action == "warn":
            con.execute("INSERT INTO member_stats(bot_id,chat_id,user_id,display_name,warnings) VALUES(?,?,?,?,1) ON CONFLICT(bot_id,chat_id,user_id) DO UPDATE SET warnings=warnings+1,display_name=excluded.display_name", (chat["bot_id"], chat["chat_id"], target_id, display_name))
            stat = con.execute("SELECT warnings FROM member_stats WHERE bot_id=? AND chat_id=? AND user_id=?", (chat["bot_id"], chat["chat_id"], target_id)).fetchone()
            notice = "اخطار مدیریت گروه برای " + display_name + " ثبت شد. مجموع اخطارها: " + str(stat["warnings"] if stat else 1)
        elif action == "mute":
            try: minutes = int(request.form.get("duration_minutes", "10"))
            except (TypeError, ValueError): minutes = 0
            if minutes < 1 or minutes > 43200:
                flash("مدت سکوت باید بین ۱ دقیقه تا ۳۰ روز باشد.", "error")
                return redirect(url_for("chat_view", chat_id=group_id))
            con.execute("INSERT INTO member_stats(bot_id,chat_id,user_id,display_name,muted_until) VALUES(?,?,?,?,?) ON CONFLICT(bot_id,chat_id,user_id) DO UPDATE SET muted_until=excluded.muted_until,display_name=excluded.display_name", (chat["bot_id"], chat["chat_id"], target_id, display_name, time.time() + minutes * 60))
            notice = "سکوت موقت " + display_name + " به مدت " + str(minutes) + " دقیقه فعال شد."
        else:
            con.execute("UPDATE member_stats SET muted_until=0 WHERE bot_id=? AND chat_id=? AND user_id=?", (chat["bot_id"], chat["chat_id"], target_id))
            notice = "سکوت موقت " + display_name + " برداشته شد."
    sent = api(chat["token"], "sendMessage", {"chat_id": chat["chat_id"], "text": notice})
    if not api_ok(sent): log.warning("Moderation notice failed: %s", sent)
    flash("اخطار ثبت شد." if action == "warn" else ("سکوت موقت اعمال شد." if action == "mute" else "سکوت عضو برداشته شد."), "success")
    return redirect(url_for("chat_view", chat_id=group_id))
@app.route("/groups/<int:group_id>/stats")
@login_required
def group_stats(group_id):
    with db() as con:
        g=con.execute("SELECT g.*,b.name bot_name FROM groups g JOIN bots b ON b.id=g.bot_id WHERE g.id=? AND b.user_id=?",(group_id,session["user_id"])).fetchone()
        if not g: return "گروه پیدا نشد",404
        members=con.execute("SELECT display_name,message_count,points,warnings FROM member_stats WHERE bot_id=? AND chat_id=? ORDER BY points DESC LIMIT 20",(g["bot_id"],g["chat_id"])).fetchall()
    page="""{% extends 'base.html' %}{% block content %}<div class="pagehead"><div><div class="eyebrow">GROUP ANALYTICS</div><h1>آمار {{g.title}}</h1><p>۲۰ عضو فعال برتر بر اساس امتیاز پیام‌ها</p></div><a class="btn ghost" href="/chats/{{g.id}}/view">بازگشت</a></div><div class="panel"><div class="featureline"><b>پیام‌های حذف‌شده</b><strong>{{g.deleted_count}}</strong></div>{% for m in members %}<div class="featureline"><span>{{m.display_name}}</span><span>{{m.message_count}} پیام · {{m.points}} امتیاز · {{m.warnings}} اخطار</span></div>{% else %}<div class="empty">هنوز آماری ثبت نشده.</div>{% endfor %}</div>{% endblock %}"""
    return render_template_string(page,g=g,members=members)


@app.route("/admin/tickets")
@login_required
def admin_tickets():
    with db() as con:
        me=con.execute("SELECT is_admin FROM users WHERE id=?",(session["user_id"],)).fetchone()
        if not me or not me["is_admin"]: return "دسترسی غیرمجاز",403
        tickets=con.execute("SELECT t.*,u.username FROM support_tickets t JOIN users u ON u.id=t.user_id ORDER BY CASE WHEN t.status='open' THEN 0 ELSE 1 END,t.id DESC").fetchall()
    page="""{% extends 'base.html' %}{% block content %}<div class="pagehead"><div><div class="eyebrow">SUPPORT INBOX</div><h1>تیکت‌های کاربران</h1></div><a class="btn ghost" href="/admin">بازگشت</a></div>{% for t in tickets %}<div class="panel"><div class="featureline"><b>#{{t.id}} · {{t.subject}}</b><span>{{t.username}} · {{t.created_at}} · {{t.status}}</span></div><p>{{t.body}}</p>{% if t.admin_reply %}<div class="featureline"><b>پاسخ قبلی شما</b></div><p>{{t.admin_reply}}</p>{% endif %}<form method="post" action="/admin/tickets/{{t.id}}/reply"><label>پاسخ به کاربر</label><textarea name="reply" rows="3" maxlength="3000" required>{{t.admin_reply or ''}}</textarea><button class="btn primary">ارسال پاسخ</button></form></div>{% else %}<div class="panel">هنوز تیکتی ثبت نشده.</div>{% endfor %}{% endblock %}"""
    return render_template_string(page,tickets=tickets)

@app.route("/admin/tickets/<int:ticket_id>/reply",methods=["POST"])
@login_required
def admin_ticket_reply(ticket_id):
    reply=request.form.get("reply","").strip()[:3000]
    with db() as con:
        me=con.execute("SELECT is_admin FROM users WHERE id=?",(session["user_id"],)).fetchone()
        if not me or not me["is_admin"]: return "دسترسی غیرمجاز",403
        ticket=con.execute("SELECT id FROM support_tickets WHERE id=?",(ticket_id,)).fetchone()
        if not ticket: return "تیکت پیدا نشد.",404
        if reply: con.execute("UPDATE support_tickets SET admin_reply=?,reply_at=CURRENT_TIMESTAMP,status='closed' WHERE id=?",(reply,ticket_id))
    flash("پاسخ تیکت ثبت شد.","success")
    return redirect(url_for("admin_tickets"))

@app.route("/tickets",methods=["GET","POST"])
@login_required
def tickets_page():
    if request.method=="POST":
        subject=request.form.get("subject","").strip()[:120]; body=request.form.get("body","").strip()[:3000]
        if subject and body:
            with db() as con: con.execute("INSERT INTO support_tickets(user_id,subject,body) VALUES(?,?,?)",(session["user_id"],subject,body))
            flash("تیکت ثبت شد.","success"); return redirect(url_for("tickets_page"))
        flash("عنوان و متن تیکت الزامی است.","error")
    with db() as con: tickets=con.execute("SELECT * FROM support_tickets WHERE user_id=? ORDER BY id DESC",(session["user_id"],)).fetchall()
    page="""{% extends 'base.html' %}{% block content %}<div class="pagehead"><div><div class="eyebrow">SUPPORT CENTER</div><h1>تیکت پشتیبانی</h1></div><a class="btn ghost" href="/dashboard">داشبورد</a></div><div class="panel"><form method="post"><label>عنوان</label><input name="subject" required maxlength="120"><label>متن پیام</label><textarea name="body" rows="4" required maxlength="3000"></textarea><button class="btn primary">ثبت تیکت</button></form></div><div class="panel"><h2>تیکت‌های من</h2>{% for t in tickets %}<div class="featureline"><b>#{{t.id}} · {{t.subject}}</b><span class="pill {{'on' if t.status=='open' else 'off'}}">{{'باز' if t.status=='open' else 'بسته'}}</span></div><p>{{t.body}}</p>{% if t.admin_reply %}<div class="featureline"><b>پاسخ پشتیبانی</b><span>{{t.reply_at}}</span></div><p>{{t.admin_reply}}</p>{% endif %}{% else %}<div class="empty">تیکتی ثبت نکردی.</div>{% endfor %}</div>{% endblock %}"""
    return render_template_string(page,tickets=tickets)

@app.route("/bots/<int:bot_id>/send", methods=["GET", "POST"])
@login_required
def send_message(bot_id):
    with db() as con:
        bot = con.execute("SELECT * FROM bots WHERE id=? AND user_id=?",
                          (bot_id, session["user_id"])).fetchone()
    if not bot:
        return "ربات پیدا نشد.", 404
    if request.method == "POST":
        chat_id, body = request.form.get("chat_id", "").strip(), request.form.get("text", "").strip()
        if not chat_id or not body:
            flash("شناسه گفتگو و متن پیام الزامی است.", "error")
        else:
            try:
                result = api(bot["token"], "sendMessage", {"chat_id": chat_id, "text": body})
                flash("پیام ارسال شد." if api_ok(result) else "ارسال ناموفق: " + str(result), 
                      "success" if api_ok(result) else "error")
            except Exception as exc:
                flash("خطا در ارسال: " + str(exc)[:180], "error")
    return render_template("send.html", bot=bot)

@app.route("/bots/<int:bot_id>/delete", methods=["POST"])
@login_required
def delete_bot(bot_id):
    with db() as con:
        cur = con.execute("DELETE FROM bots WHERE id=? AND user_id=?", (bot_id, session["user_id"]))
        if not cur.rowcount:
            return "ربات پیدا نشد.", 404
    stop_worker(bot_id)
    flash("ربات و گروه‌های ثبت‌شده‌اش حذف شدند.", "success")
    return redirect(url_for("dashboard"))


@app.route("/admin")
@login_required
def admin_panel():
    with db() as con:
        me=con.execute("SELECT is_admin FROM users WHERE id=?",(session["user_id"],)).fetchone()
        if not me or not me["is_admin"]: return "دسترسی غیرمجاز",403
        users=con.execute("SELECT u.*,(SELECT COUNT(*) FROM bots b WHERE b.user_id=u.id) AS bot_count FROM users u ORDER BY u.id DESC").fetchall()
    return render_template("admin.html",users=users,today=date.today().isoformat())

@app.route("/admin/users/create",methods=["POST"])
@login_required
def admin_create_user():
    username=request.form.get("username","").strip(); password=request.form.get("password","")
    end=request.form.get("subscription_end","").strip() or None
    with db() as con:
        me=con.execute("SELECT is_admin FROM users WHERE id=?",(session["user_id"],)).fetchone()
        if not me or not me["is_admin"]: return "دسترسی غیرمجاز",403
        if len(username)<3 or len(password)<8: flash("نام کاربری حداقل ۳ و رمز عبور حداقل ۸ کاراکتر باشد.","error")
        else:
            try:
                if end: date.fromisoformat(end)
                con.execute("INSERT INTO users(username,password_hash,subscription_end,is_active) VALUES(?,?,?,1)",(username,generate_password_hash(password),end))
                flash("حساب ساخته شد.","success")
            except sqlite3.IntegrityError: flash("این نام کاربری وجود دارد.","error")
            except ValueError: flash("تاریخ اشتراک معتبر نیست.","error")
    return redirect(url_for("admin_panel"))

@app.route("/admin/users/<int:user_id>/update",methods=["POST"])
@login_required
def admin_update_user(user_id):
    end=request.form.get("subscription_end","").strip() or None
    active=1 if request.form.get("is_active")=="1" else 0
    password=request.form.get("password","")
    try:
        if end: date.fromisoformat(end)
    except ValueError:
        flash("تاریخ اشتراک معتبر نیست.","error"); return redirect(url_for("admin_panel"))
    with db() as con:
        me=con.execute("SELECT is_admin FROM users WHERE id=?",(session["user_id"],)).fetchone()
        target=con.execute("SELECT * FROM users WHERE id=?",(user_id,)).fetchone()
        if not me or not me["is_admin"]: return "دسترسی غیرمجاز",403
        if not target: return "کاربر پیدا نشد",404
        if target["is_admin"] and user_id==session["user_id"] and not active:
            flash("نمی‌توانی مدیر فعلی را غیرفعال کنی.","error"); return redirect(url_for("admin_panel"))
        if password and len(password)<8:
            flash("رمز عبور حداقل ۸ کاراکتر باشد.","error"); return redirect(url_for("admin_panel"))
        if password: con.execute("UPDATE users SET is_active=?,subscription_end=?,password_hash=? WHERE id=?",(active,end,generate_password_hash(password),user_id))
        else: con.execute("UPDATE users SET is_active=?,subscription_end=? WHERE id=?",(active,end,user_id))
        if not active or (end and end<date.today().isoformat()):
            bots=con.execute("SELECT id FROM bots WHERE user_id=?",(user_id,)).fetchall()
            con.execute("UPDATE bots SET enabled=0 WHERE user_id=?",(user_id,))
            for b in bots: stop_worker(b["id"])
    flash("تغییرات ذخیره شد.","success")
    return redirect(url_for("admin_panel"))



@app.route("/bots/manage")
@login_required
def manage_bots():
    with db() as con:
        bots=con.execute("SELECT * FROM bots WHERE user_id=? ORDER BY id DESC",(session["user_id"],)).fetchall()
    page="""{% extends 'base.html' %}{% block content %}
<div class="pagehead"><div><div class="eyebrow">BOT ACTIVATION</div><h1>فعال‌سازی <em>ربات</em></h1><p>ربات‌هایت را اضافه کن، روشن و خاموش کن یا حذف کن.</p></div><a class="btn ghost" href="/dashboard">داشبورد</a></div>
<div class="panel"><div class="eyebrow">NEW BOT</div><h2>افزودن ربات جدید</h2><form method="post" action="/bots/add" class="formgrid"><div><label>نام نمایشی</label><input name="name" placeholder="مثلاً ربات گروه"></div><div><label>توکن روبیکا</label><input name="token" type="password" required autocomplete="new-password" placeholder="توکن محرمانه"></div><button class="btn primary">بررسی و افزودن ربات</button></form></div>
<div class="panel"><div class="eyebrow">YOUR CONNECTIONS</div><h2>ربات‌های ثبت‌شده</h2>{% for b in bots %}<div class="listrow"><div class="botmark">✦</div><div class="grow"><b>{{b.name}}</b><small>{{'فعال' if b.enabled else 'خاموش'}} · {{b.last_seen or 'بدون فعالیت'}}</small>{% if b.last_error %}<small class="errorline">{{b.last_error}}</small>{% endif %}</div><form method="post" action="/bots/{{b.id}}/toggle"><button class="btn {{'danger' if b.enabled else 'success'}}">{{'خاموش کردن' if b.enabled else 'روشن کردن'}}</button></form><form method="post" action="/bots/{{b.id}}/delete" onsubmit="return confirm('ربات حذف شود؟')"><button class="btn muted">حذف</button></form></div>{% else %}<div class="empty">هنوز رباتی ثبت نکرده‌ای.</div>{% endfor %}</div>{% endblock %}"""
    return render_template_string(page,bots=bots)

@app.route("/bots/<int:bot_id>/view")
@login_required
def bot_view(bot_id):
    with db() as con:
        bot=con.execute("SELECT * FROM bots WHERE id=? AND user_id=?",(bot_id,session["user_id"])).fetchone()
        if not bot: return "ربات پیدا نشد",404
        chats=con.execute("SELECT * FROM groups WHERE bot_id=? ORDER BY last_seen DESC",(bot_id,)).fetchall()
    page="""{% extends 'base.html' %}{% block content %}
<div class="pagehead"><div><div class="eyebrow">BOT WORKSPACE</div><h1>{{bot.name}}</h1><p>گروه‌ها و گفتگوهایی که این ربات شناسایی کرده است.</p></div><a class="btn ghost" href="/dashboard">بازگشت</a></div>
<div class="panel"><div class="split"><div><span class="eyebrow">BOT STATUS</span><h2>{{'روشن' if bot.enabled else 'خاموش'}}</h2></div><form method="post" action="/bots/{{bot.id}}/toggle"><button class="btn {{'danger' if bot.enabled else 'success'}}">{{'خاموش کردن ربات' if bot.enabled else 'فعال‌سازی ربات'}}</button></form></div></div>
<div class="panel"><div class="eyebrow">CHATS</div><h2>گروه‌ها و پیوی‌ها</h2>{% for c in chats %}<a class="chatrow" href="/chats/{{c.id}}/view"><span class="chaticon">{{'◈' if c.chat_type|lower=='group' else '●'}}</span><span class="grow"><b>{{c.title}}</b><small>{{'گروه' if c.chat_type|lower=='group' else 'گفتگوی خصوصی'}} · آخرین فعالیت {{c.last_seen or '—'}}</small></span><span class="arrow">←</span></a>{% else %}<div class="empty">هنوز گفتگویی ثبت نشده. ربات را روشن کن و در گروه پیام بفرست.</div>{% endfor %}</div>{% endblock %}"""
    return render_template_string(page,bot=bot,chats=chats)

@app.route("/chats/<int:chat_id>/view",methods=["GET","POST"])
@login_required
def chat_view(chat_id):
    with db() as con:
        chat=con.execute("""SELECT g.*,b.id AS bot_id,b.name AS bot_name,b.enabled AS bot_enabled,b.token
          FROM groups g JOIN bots b ON b.id=g.bot_id WHERE g.id=? AND b.user_id=?""",(chat_id,session["user_id"])).fetchone()
    if not chat: return "گفتگو پیدا نشد",404
    if request.method=="POST":
        owner_name=request.form.get("owner_name","").strip()[:100]
        owner_id=request.form.get("owner_id","").strip()[:100]
        owner_username=request.form.get("owner_username","").strip().lstrip("@")[:100]
        admin_ids=request.form.get("admin_ids","").strip()[:3000]
        with db() as con:
            con.execute("UPDATE groups SET owner_name=?,owner_id=?,owner_username=?,admin_ids=? WHERE id=?",(owner_name,owner_id,owner_username,admin_ids,chat_id))
        flash("اطلاعات مالک گروه ذخیره شد.", "success")
        return redirect(url_for("chat_view",chat_id=chat_id))
    return render_template("chat.html",chat=chat)


@app.route("/groups/<int:chat_id>/leave", methods=["POST"])
@login_required
def leave_group(chat_id):
    with db() as con:
        group = con.execute("""SELECT g.id,g.chat_id,g.bot_id,b.token
            FROM groups g JOIN bots b ON b.id=g.bot_id
            WHERE g.id=? AND b.user_id=? AND LOWER(g.chat_type)='group'""",
            (chat_id, session["user_id"])).fetchone()
    if not group:
        return "گروه پیدا نشد.", 404
    try:
        result = api(group["token"], "leaveChat", {"chat_id": str(group["chat_id"])}, timeout=15)
        if not api_ok(result):
            detail = result.get("description") or result.get("message") or result.get("status_det") or str(result)
            flash("خروج ربات از گروه ناموفق بود: " + str(detail)[:220], "error")
            return redirect(url_for("chat_view", chat_id=chat_id))
        with db() as con:
            con.execute("DELETE FROM groups WHERE id=? AND bot_id=?", (chat_id, group["bot_id"]))
            con.execute("DELETE FROM blocked_chats WHERE bot_id=? AND chat_id=?", (group["bot_id"], str(group["chat_id"])))
        flash("ربات با موفقیت از گروه خارج شد.", "success")
        return redirect(url_for("bot_view", bot_id=group["bot_id"]))
    except Exception as exc:
        flash("خروج ربات از گروه ناموفق بود: " + str(exc)[:220], "error")
        return redirect(url_for("chat_view", chat_id=chat_id))


@app.route("/groups/<int:chat_id>/remove", methods=["POST"])
@login_required
def remove_group(chat_id):
    with db() as con:
        chat=con.execute("""SELECT g.id,g.chat_id,g.chat_type,g.bot_id
            FROM groups g JOIN bots b ON b.id=g.bot_id
            WHERE g.id=? AND b.user_id=?""",(chat_id,session["user_id"])).fetchone()
    if not chat: return "گروه پیدا نشد",404
    if str(chat["chat_type"]).lower() != "group":
        flash("حذف فقط برای گروه‌ها فعال است.","error")
        return redirect(url_for("chat_view",chat_id=chat_id))
    with db() as con:
        con.execute("INSERT OR IGNORE INTO blocked_chats(bot_id,chat_id) VALUES(?,?)",(chat["bot_id"],chat["chat_id"]))
        con.execute("DELETE FROM groups WHERE id=?",(chat_id,))
    flash("گروه حذف شد و ربات دیگر در آن فعالیت نمی‌کند.","success")
    return redirect(url_for("bot_view",bot_id=chat["bot_id"]))

@app.route("/messages")
@login_required
def messages_page():
    kind=request.args.get("type","group")
    if kind not in ("group","private"): kind="group"
    with db() as con:
        chats=con.execute("""SELECT g.*,b.name AS bot_name,b.enabled AS bot_enabled,b.id AS bot_id
          FROM groups g JOIN bots b ON b.id=g.bot_id WHERE b.user_id=? AND
          1=1 ORDER BY g.last_seen DESC""",(session["user_id"],)).fetchall()
    chats=[c for c in chats if (str(c["chat_type"]).lower()=="group") == (kind=="group")]
    page="""{% extends 'base.html' %}{% block content %}
<div class="pagehead"><div><div class="eyebrow">MESSAGE CENTER</div><h1>ارسال <em>پیام</em></h1><p>مخاطب را انتخاب کن و پیام را از طرف ربات بفرست.</p></div><a class="btn ghost" href="/dashboard">داشبورد</a></div>
<div class="tabs"><a class="{{'active' if kind=='group' else ''}}" href="/messages?type=group">گروه‌ها</a><a class="{{'active' if kind=='private' else ''}}" href="/messages?type=private">پیوی‌ها</a></div>
<div class="panel">{% for c in chats %}<a class="chatrow" href="/chats/{{c.id}}/view"><span class="chaticon">✉</span><span class="grow"><b>{{c.title}}</b><small>{{c.bot_name}} · {{'روشن' if c.bot_enabled else 'خاموش'}}</small></span><span class="arrow">ارسال ←</span></a>{% else %}<div class="empty">در این بخش هنوز گفتگویی شناسایی نشده است.</div>{% endfor %}</div>{% endblock %}"""
    return render_template_string(page,kind=kind,chats=chats)

@app.route("/profile")
@login_required
def profile_page():
    with db() as con:
        account=con.execute("SELECT * FROM users WHERE id=?",(session["user_id"],)).fetchone()
        bots=con.execute("SELECT * FROM bots WHERE user_id=? ORDER BY id DESC",(session["user_id"],)).fetchall()
    days=subscription_days(account)
    page="""{% extends 'base.html' %}{% block content %}
<div class="pagehead"><div><div class="eyebrow">MY PROFILE</div><h1>پروفایل <em>من</em></h1><p>وضعیت حساب و اشتراک شما</p></div><a class="btn ghost" href="/dashboard">داشبورد</a></div>
<div class="profilehero"><div class="eyebrow">SUBSCRIPTION STATUS</div><div class="count">{{'∞' if days is none else (days if days>=0 else 0)}}</div><h2>{{'روز تا پایان اشتراک' if days is not none else 'اشتراک بدون تاریخ پایان'}}</h2><div class="progress"><i style="width:{{100 if days is none else (0 if days<0 else (100 if days>30 else (days/30*100)))}}%"></i></div><p>{{'پایان اشتراک: ' ~ account.subscription_end if account.subscription_end else 'تاریخ انقضا تعیین نشده است'}}</p><a class="btn primary" href="https://rubika.ir/Aryanhaa" target="_blank" rel="noopener">افزایش اشتراک</a><span class="pill {{'on' if account_allowed else 'off'}}">{{'حساب فعال' if account_allowed else 'اشتراک منقضی یا حساب غیرفعال'}}</span></div>
<div class="panel"><div class="eyebrow">MY BOTS</div><h2>ربات‌های من</h2>{% for b in bots %}<a class="chatrow" href="/bots/{{b.id}}/view"><span class="chaticon">✦</span><span class="grow"><b>{{b.name}}</b><small>{{'فعال' if b.enabled else 'خاموش'}}</small></span><span class="arrow">←</span></a>{% else %}<div class="empty">رباتی ثبت نشده.</div>{% endfor %}</div>{% endblock %}"""
    return render_template_string(page,account=account,days=days,account_allowed=account_allowed(account),bots=bots)


@app.route("/health")
def health():
    return {"ok": True, "service": "DARK BOT", "version": VERSION}

init_db()
if __name__ == "__main__":
    ensure_runtime()
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)