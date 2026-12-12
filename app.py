import os, time, sqlite3, logging
import requests
from collections import deque
from flask import Flask, request, abort

TOKEN         = os.environ["MAXBOTTOKEN"]
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "")
ADMIN_ID      = int(os.environ.get("ADMIN_ID", "0"))
CHANNEL_ID    = os.environ.get("CHANNEL_ID", "")
DIGEST_TEXT   = ("Вы ещё не подписались на канал «Рыбалка в Кайф». "
                 "Подпишитесь — и получите доступ к материалам: https://max.ru/join/...")
DIGEST_COOLDOWN = 86400

API = "https://platform-api2.max.ru"

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
    user_id INTEGER PRIMARY KEY,
    name    TEXT,
    status  TEXT CHECK(status IN ('subscribed','unsubscribed','not_subscribed')),
    updated INTEGER);
CREATE INDEX IF NOT EXISTS idx_users_status ON users(status);
CREATE TABLE IF NOT EXISTS processed(mid TEXT PRIMARY KEY, ts INTEGER);
"""

def db():
    c = sqlite3.connect(os.environ.get("DATA_DIR", "/app/data") + "/max_channel.db")
    c.execute(SCHEMA); return c

def set_status(uid, name, status):
    ts = int(time.time())
    db().execute("INSERT INTO users(user_id,name,status,updated) VALUES(?,?,?,?) "
        "ON CONFLICT(user_id) DO UPDATE SET name=excluded.name,status=excluded.status,updated=excluded.updated",
        (uid, name, status, ts)); db().commit()

def get_list(status):
    return db().execute("SELECT user_id,name FROM users WHERE status=?", (status,)).fetchall()

def is_new(mid):
    if not mid: return True
    try:
        db().execute("INSERT OR IGNORE INTO processed(mid,ts) VALUES(?,?)", (str(mid), int(time.time())))
        db().commit()
        return db().execute("SELECT changes()").fetchone()[0] == 1
    except Exception:
        return True

def send_text(to, text):
    try:
        r = requests.post(f"{API}/messages", headers={"Authorization": TOKEN, "Content-Type": "application/json"},
                          json={"chat_id": to, "text": text}, timeout=10)
        r.raise_for_status(); return True
    except Exception as e:
        logging.warning(f"send to {to} failed: {e}"); return False

app = Flask(__name__)

@app.before_request
def check_secret():
    if request.method == "HEAD" and request.path == "/webhook":
        return "", 200
    if WEBHOOK_SECRET and request.headers.get("X-Max-Bot-Api-Secret") != WEBHOOK_SECRET:
        abort(403)

@app.route("/health")
def health():
    return {"status": "ok"}, 200

@app.route("/webhook", methods=["POST"])
def webhook():
    update = request.get_json(silent=True) or {}
    mid = (update.get("message") or {}).get("body", {}).get("mid") or update.get("mid")
    if not is_new(mid):
        return "", 200

    utype = update.get("update_type", "")
    uid   = update.get("user_id") or update.get("from_id") or (update.get("message") or {}).get("from_id")
    name  = update.get("user_name") or update.get("from_name") or str(uid)

    if utype in ("bot_added", "bot_started"):
        set_status(uid, name, "subscribed")
    elif utype in ("bot_removed", "bot_stopped"):
        set_status(uid, name, "unsubscribed")
    elif utype == "message_created":
        text = ((update.get("message") or {}).get("body", {}).get("text") or "").strip()
        if not uid: return "", 200
        if text == "/start":
            row = db().execute("SELECT status FROM users WHERE user_id=?", (uid,)).fetchone()
            if not row or row[0] != "subscribed":
                set_status(uid, name, "not_subscribed")
            send_text(uid, "Привет! Проверю подписку на канал и пришлю напоминание, если её нет.")
        elif text == "/list" and uid == ADMIN_ID:
            parts = text.split()
            st = parts[1] if len(parts) > 1 else "not_subscribed"
            if st not in ("subscribed", "unsubscribed", "not_subscribed"):
                send_text(uid, "Укажи статус: /list subscribed | unsubscribed | not_subscribed"); return "", 200
            rows = get_list(st)
            send_text(uid, f"{st}: {len(rows)}\n" + "\n".join(f"{u} — {n}" for u, n in rows[:50]))
        elif text == "/digest" and uid == ADMIN_ID:
            rows = get_list("not_subscribed"); sent = 0
            now = int(time.time())
            for u, n in rows:
                r = db().execute("SELECT updated FROM users WHERE user_id=?", (u,)).fetchone()
                if r and now - r[0] < DIGEST_COOLDOWN:
                    continue
                if send_text(u, DIGEST_TEXT):
                    sent += 1
                    db().execute("UPDATE users SET updated=? WHERE user_id=?", (now, u))
                time.sleep(0.5)
            db().commit()
            send_text(uid, f"Дожим отправлен: {sent} из {len(rows)} (не чаще раза в сутки на человека)")

    return "", 200

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "3000"))
    app.run(host="0.0.0.0", port=port)
