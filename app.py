import os, re, time, sqlite3, threading, requests
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, session, flash
from werkzeug.security import generate_password_hash, check_password_hash

APP_SECRET = os.environ.get("DARKBOT_SECRET", "change-this-secret-before-deploy")
DB = os.environ.get("DARKBOT_DB", "darkbot.db")
API = "https://botapi.rubika.ir/v3/{}/{}"
app = Flask(__name__)
app.secret_key = APP_SECRET
workers = {}
workers_lock = threading.Lock()

# URL detector: common web links, www links, and bare common domains.
LINK_RE = re.compile(
    r"(?i)(?:https?://|www\\.)\\S+|\\b(?:[a-z0-9-]+\\.)+(?:com|ir|net|org|info|biz|co|io|me|app|dev|shop|site|xyz|online|link|tv|gg| ru|uk|us|de|fr|tr|рф)\\b(?:/\\S*)?"
)

def db():
    con = sqlite3.connect(DB, timeout=20)
    con.row_factory = sqlite3.Row
    return con

def init_db():
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL)""")
        con.execute("""CREATE TABLE IF NOT EXISTS bots(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
            name TEXT NOT NULL, token TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")
        # Safe migration for databases created by the first version.
        cols = [r["name"] for r in con.execute("PRAGMA table_info(bots)").fetchall()]
        if "enabled" not in cols:
            con.execute("ALTER TABLE bots ADD COLUMN enabled INTEGER NOT NULL DEFAULT 0")

def api(token, method, payload=None, timeout=15):
    r = requests.post(API.format(token, method), json=payload or {}, timeout=timeout)
    r.raise_for_status()
    return r.json()

def has_link(text):
    return bool(text and LINK_RE.search(text))

def delete_link_message(token, chat_id, message_id):
    try:
        result = api(token, "deleteMessage", {"chat_id": str(chat_id), "message_id": str(message_id)})
        return result.get("status") == "OK"
    except Exception:
        return False

def worker_loop(bot_id, token, stop_event):
    offset = None
    while not stop_event.is_set():
        try:
            payload = {"limit": 100}
            if offset:
                payload["offset_id"] = offset
            result = api(token, "getUpdates", payload, timeout=25)
            data = result.get("data") or {}
            updates = data.get("updates") or result.get("updates") or []
            next_offset = data.get("next_offset_id") or result.get("next_offset_id")
            for item in updates:
                update = item.get("update", item)
                msg = update.get("new_message") or update.get("updated_message")
                if not msg:
                    continue
                text = msg.get("text") or ""
                chat_id = update.get("chat_id") or item.get("chat_id")
                message_id = msg.get("message_id")
                # Only text links are checked in this starter version.
                if chat_id and message_id and has_link(text):
                    delete_link_message(token, chat_id, message_id)
            if next_offset:
                offset = str(next_offset)
            elif updates:
                last_id = updates[-1].get("update_id") or updates[-1].get("id")
                if last_id:
                    offset = str(last_id)
            stop_event.wait(1.5 if updates else 3)
        except Exception:
            stop_event.wait(5)

def start_worker(bot_id, token):
    with workers_lock:
        old = workers.get(bot_id)
        if old and old[0].is_alive():
            return
        stop_event = threading.Event()
        thread = threading.Thread(target=worker_loop, args=(bot_id, token, stop_event), daemon=True)
        workers[bot_id] = (stop_event, thread)
        thread.start()

def stop_worker(bot_id):
    with workers_lock:
        item = workers.get(bot_id)
        if item:
            item[0].set()
            workers.pop(bot_id, None)

def sync_workers():
    with db() as con:
        rows = con.execute("SELECT id,token FROM bots WHERE enabled=1").fetchall()
    for row in rows:
        start_worker(row["id"], row["token"])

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
    if request.method == "POST":
        username, password = request.form.get("username","").strip(), request.form.get("password","")
        if len(username) < 3 or len(password) < 8:
            flash("نام کاربری حداقل ۳ و رمز عبور حداقل ۸ کاراکتر باشد.", "error")
        else:
            try:
                with db() as con:
                    cur = con.execute("INSERT INTO users(username,password_hash) VALUES(?,?)",
                                      (username, generate_password_hash(password)))
                    session["user_id"], session["username"] = cur.lastrowid, username
                return redirect(url_for("dashboard"))
            except sqlite3.IntegrityError:
                flash("این نام کاربری قبلاً ثبت شده است.", "error")
    return render_template("auth.html", mode="register")

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username, password = request.form.get("username","").strip(), request.form.get("password","")
        with db() as con:
            user = con.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if user and check_password_hash(user["password_hash"], password):
            session["user_id"], session["username"] = user["id"], user["username"]
            return redirect(url_for("dashboard"))
        flash("نام کاربری یا رمز عبور اشتباه است.", "error")
    return render_template("auth.html", mode="login")

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))

@app.route("/dashboard")
@login_required
def dashboard():
    with db() as con:
        bots = con.execute("SELECT id,name,enabled,created_at FROM bots WHERE user_id=? ORDER BY id DESC",
                           (session["user_id"],)).fetchall()
    return render_template("dashboard.html", bots=bots)

@app.route("/bots/add", methods=["POST"])
@login_required
def add_bot():
    name, token = request.form.get("name","ربات من").strip()[:60], request.form.get("token","").strip()
    if not token:
        flash("توکن ربات را وارد کن.", "error")
        return redirect(url_for("dashboard"))
    try:
        result = api(token, "getMe", {}, timeout=12)
        if result.get("status") != "OK":
            flash("روبیکا توکن را تأیید نکرد. توکن را بررسی کن.", "error")
            return redirect(url_for("dashboard"))
    except Exception:
        flash("ارتباط با API روبیکا برقرار نشد؛ دوباره امتحان کن.", "error")
        return redirect(url_for("dashboard"))
    with db() as con:
        cur = con.execute("INSERT INTO bots(user_id,name,token,enabled) VALUES(?,?,?,0)",
                          (session["user_id"], name or "ربات من", token))
        bot_id = cur.lastrowid
    flash("ربات اضافه شد. برای شروع حذف لینک، کلید فعال‌سازی را روشن کن.", "success")
    return redirect(url_for("dashboard"))

@app.route("/bots/<int:bot_id>/toggle", methods=["POST"])
@login_required
def toggle_bot(bot_id):
    with db() as con:
        bot = con.execute("SELECT * FROM bots WHERE id=? AND user_id=?",
                          (bot_id, session["user_id"])).fetchone()
        if not bot:
            return "ربات پیدا نشد.", 404
        enabled = 0 if bot["enabled"] else 1
        con.execute("UPDATE bots SET enabled=? WHERE id=?", (enabled, bot_id))
    if enabled:
        start_worker(bot_id, bot["token"])
        flash("حذف لینک فعال شد. ربات باید در گروه ادمین و دارای دسترسی حذف پیام باشد.", "success")
    else:
        stop_worker(bot_id)
        flash("ربات متوقف شد.", "success")
    return redirect(url_for("dashboard"))

@app.route("/bots/<int:bot_id>/send", methods=["GET", "POST"])
@login_required
def send_message(bot_id):
    with db() as con:
        bot = con.execute("SELECT * FROM bots WHERE id=? AND user_id=?",
                          (bot_id, session["user_id"])).fetchone()
    if not bot:
        return "ربات پیدا نشد.", 404
    if request.method == "POST":
        chat_id, text = request.form.get("chat_id","").strip(), request.form.get("text","").strip()
        if not chat_id or not text:
            flash("شناسه گفتگو و متن پیام الزامی است.", "error")
        else:
            try:
                result = api(bot["token"], "sendMessage", {"chat_id":chat_id,"text":text})
                flash("پیام ارسال شد." if result.get("status")=="OK" else "ارسال ناموفق بود.", 
                      "success" if result.get("status")=="OK" else "error")
            except Exception:
                flash("خطا در ارتباط با روبیکا.", "error")
    return render_template("send.html", bot=bot)

if __name__ == "__main__":
    init_db()
    sync_workers()
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT",5000)), debug=False)
