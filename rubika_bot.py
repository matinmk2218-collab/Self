import asyncio
import logging
import mimetypes
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime, timezone

import requests
from dotenv import load_dotenv
from cryptography.fernet import Fernet, InvalidToken

load_dotenv()
log = logging.getLogger("selfbot.rubika")
API = "https://botapi.rubika.ir/v3/{}/{}"
DB_PATH = os.getenv("DB_PATH", "data/bot.sqlite3").strip()
MAIN_TOKEN = os.getenv("RUBIKA_BOT_TOKEN", "").strip()
STORE_TOKEN = os.getenv("RUBIKA_STORAGE_TOKEN", "").strip()
ROOT_ADMINS = {x.strip() for x in os.getenv("RUBIKA_ADMIN_IDS", "").split(",") if x.strip()}
STORE_CHAT_ID = os.getenv("RUBIKA_STORAGE_CHAT_ID", "").strip()
APP_SECRET = os.getenv("APP_SECRET", "").strip()
POLL_SECONDS = 2
states = {}
main_username = ""
storage_username = ""
fernet = Fernet(APP_SECRET.encode()) if APP_SECRET else None


def db():
    folder = os.path.dirname(DB_PATH)
    if folder:
        os.makedirs(folder, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def init_schema():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS rubika_admins(user_id TEXT PRIMARY KEY, added_by TEXT NOT NULL, added_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS rubika_bundles(token TEXT PRIMARY KEY, owner_id TEXT NOT NULL, created_at TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS rubika_bundle_items(id INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT NOT NULL, file_id TEXT NOT NULL, file_name TEXT, caption TEXT);
        CREATE TABLE IF NOT EXISTS rubika_encrypted(code TEXT PRIMARY KEY, encrypted_text TEXT NOT NULL, created_at TEXT NOT NULL);
        """)
        for uid in ROOT_ADMINS:
            con.execute("INSERT OR IGNORE INTO rubika_admins(user_id,added_by,added_at) VALUES(?,?,?)",
                        (uid, uid, datetime.now(timezone.utc).isoformat()))


def api(token, method, data=None, timeout=35):
    response = requests.post(API.format(token, method), json=data or {}, timeout=timeout)
    response.raise_for_status()
    payload = response.json()
    if payload.get("status") not in (None, "OK"):
        raise RuntimeError(f"Rubika {method}: {payload}")
    return payload.get("data", payload)


def is_admin(uid):
    if not uid:
        return False
    with db() as con:
        return con.execute("SELECT 1 FROM rubika_admins WHERE user_id=?", (str(uid),)).fetchone() is not None


def keypad(rows):
    return {"rows": [{"buttons": [{"id": bid, "type": "Simple", "button_text": label} for bid, label in row]} for row in rows]}


def send(token, chat_id, text, rows=None, reply_to=None):
    data = {"chat_id": str(chat_id), "text": text}
    if rows:
        data["inline_keypad"] = keypad(rows)
    if reply_to:
        data["reply_to_message_id"] = str(reply_to)
    return api(token, "sendMessage", data)


def home(chat_id, uid):
    rows = []
    if is_admin(uid):
        rows.append([("rb_share", "📁 ساخت لینک فایل")])
        rows.append([("rb_admins", "👥 مدیریت ادمین‌ها")])
        rows.append([("rb_links", "🔗 لینک‌های ساخته‌شده")])
    rows.extend([[("rb_rates", "💱 نرخ ارز")], [("rb_encrypt", "🔐 رمزی کردن پیام")]])
    send(MAIN_TOKEN, chat_id, "✨ به ربات Self خوش اومدی\nیکی از خدمات زیر رو انتخاب کن:", rows)


def send_storage_file(file_id, chat_id):
    return api(STORE_TOKEN, "sendFile", {"chat_id": str(chat_id), "file_id": str(file_id)})


def get_file_url(file_id):
    data = api(MAIN_TOKEN, "getFile", {"file_id": file_id})
    return data.get("download_url") or data.get("file", {}).get("download_url")


def upload_to_storage(file_id, file_name):
    if not STORE_CHAT_ID:
        raise RuntimeError("RUBIKA_STORAGE_CHAT_ID is required")
    download_url = get_file_url(file_id)
    if not download_url:
        raise RuntimeError("Rubika getFile did not return download_url")
    downloaded = requests.get(download_url, timeout=90)
    downloaded.raise_for_status()
    raw = downloaded.content
    mime = mimetypes.guess_type(file_name or "")[0] or "application/octet-stream"
    if mime.startswith("image/"):
        kind = "Image"
    elif mime.startswith("video/"):
        kind = "Video"
    elif mime.startswith("audio/"):
        kind = "Voice" if "voice" in (file_name or "").lower() else "Music"
    else:
        kind = "File"
    req = api(STORE_TOKEN, "requestSendFile", {"type": kind})
    upload_url = req.get("upload_url")
    if not upload_url:
        raise RuntimeError("requestSendFile did not return upload_url")
    up = requests.post(upload_url, files={"file": (file_name or "shared_file", raw, mime)}, timeout=120)
    up.raise_for_status()
    result = up.json()
    data = result.get("data", result)
    stored_id = data.get("file_id")
    if not stored_id:
        raise RuntimeError(f"Rubika upload did not return file_id: {result}")
    # Store the uploaded object in the storage bot's own private chat as a durable copy.
    send_storage_file(stored_id, STORE_CHAT_ID)
    return stored_id


def deliver_bundle(chat_id, token):
    with db() as con:
        bundle = con.execute("SELECT active FROM rubika_bundles WHERE token=?", (token,)).fetchone()
        items = con.execute("SELECT file_id FROM rubika_bundle_items WHERE token=? ORDER BY id", (token,)).fetchall()
    if not bundle or not bundle["active"] or not items:
        send(STORE_TOKEN, chat_id, "❌ این لینک نامعتبر یا غیرفعال است.")
        return
    send(STORE_TOKEN, chat_id, "📥 فایل‌ها در حال ارسال هستند:")
    message_ids = []
    for item in items:
        try:
            result = send_storage_file(item["file_id"], chat_id)
            mid = result.get("message_id")
            if mid:
                message_ids.append(str(mid))
        except Exception:
            log.exception("Rubika storage delivery failed")
    if not message_ids:
        send(STORE_TOKEN, chat_id, "⚠️ ارسال فایل‌ها انجام نشد.")
        return
    warning = send(STORE_TOKEN, chat_id, "فایل‌ها را ذخیره کن؛ پیام‌ها تا ۳۰ ثانیه دیگر حذف می‌شوند.")
    if warning.get("message_id"):
        message_ids.append(str(warning["message_id"]))
    async def cleanup():
        await asyncio.sleep(30)
        for mid in message_ids:
            try:
                await asyncio.to_thread(api, STORE_TOKEN, "deleteMessage",
                                        {"chat_id": str(chat_id), "message_id": mid})
            except Exception:
                log.info("Could not delete Rubika delivered message %s", mid)
    asyncio.create_task(cleanup())


def create_link(uid, chat_id):
    token = secrets.token_urlsafe(9).replace("-", "").replace("_", "")[:12]
    with db() as con:
        con.execute("INSERT INTO rubika_bundles(token,owner_id,created_at,active) VALUES(?,?,?,1)",
                    (token, str(uid), datetime.now(timezone.utc).isoformat()))
        count = con.execute("SELECT COUNT(*) FROM rubika_bundle_items WHERE token=?", (token,)).fetchone()[0]
    return token


def finish_bundle(chat_id, uid):
    token = states.pop(str(uid), {}).get("token")
    if not token:
        send(MAIN_TOKEN, chat_id, "هنوز فایلی دریافت نشده است.")
        return
    with db() as con:
        count = con.execute("SELECT COUNT(*) FROM rubika_bundle_items WHERE token=?", (token,)).fetchone()[0]
    if not count:
        send(MAIN_TOKEN, chat_id, "هیچ فایلی برای ساخت لینک ثبت نشده است.")
        return
    link = f"https://rubika.ir/{storage_username}?start=f_{token}"
    send(MAIN_TOKEN, chat_id, f"✅ لینک آماده شد:\n{link}\nتعداد فایل: {count}")


def rate_text():
    from bs4 import BeautifulSoup
    import requests as rq
    def price(url):
        response = rq.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
        response.raise_for_status()
        text = BeautifulSoup(response.text, "html.parser").get_text(" ", strip=True)
        text = text.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
        match = re.search(r"(?:نرخ\s*فعلی|قیمت\s*زنده)\s*[:：]*\s*([0-9][0-9,]*)", text)
        if not match:
            raise ValueError("Price not found")
        return f"{int(match.group(1).replace(',', '')):,}"
    try:
        dollar = price("https://www.tgju.org/profile/price_dollar_rl")
        gold = price("https://www.tgju.org/profile/geram18")
        return f"🇺🇸 دلار آزاد: {dollar} ریال\n🪙 طلای ۱۸ عیار: {gold} ریال"
    except Exception:
        log.exception("Rubika rates lookup failed")
        return "⚠️ دریافت نرخ از TGJU فعلاً ممکن نیست."


def process_update(update, storage=False):
    global main_username, storage_username
    chat_id = str(update.get("chat_id") or "")
    msg = update.get("new_message") or update.get("updated_message") or {}
    if not chat_id or not msg:
        return
    uid = str(msg.get("sender_id") or "")
    text = (msg.get("text") or "").strip()
    aux = msg.get("aux_data") or {}
    start_id = (aux.get("start_id") or "").strip()
    button_id = (aux.get("button_id") or "").strip()
    if storage:
        payload = start_id
        if not payload and text.startswith("/start"):
            parts = text.split(maxsplit=1)
            payload = parts[1] if len(parts) > 1 else ""
        if payload.startswith("f_"):
            deliver_bundle(chat_id, payload[2:])
        else:
            send(STORE_TOKEN, chat_id, "برای دریافت فایل، لینک اختصاصی را باز کن.")
        return

    if start_id.startswith("f_"):
        # A link opened on the main bot is accepted for backwards compatibility.
        deliver_bundle(chat_id, start_id[2:])
        return
    if start_id.startswith("m_"):
        read_encrypted(chat_id, start_id[2:])
        return
    if text.startswith("/start") or text == "شروع":
        if start_id.startswith("f_"):
            deliver_bundle(chat_id, start_id[2:])
        else:
            home(chat_id, uid)
        return
    if text in ("/id", "شناسه"):
        send(MAIN_TOKEN, chat_id, f"شناسه کاربری روبیکا (برای RUBIKA_ADMIN_IDS): {uid}\\nشناسه چت خصوصی (برای RUBIKA_STORAGE_CHAT_ID): {chat_id}")
        return
    if text.startswith("/addadmin") and uid in ROOT_ADMINS:
        parts = text.split()
        if len(parts) == 2:
            with db() as con:
                con.execute("INSERT OR IGNORE INTO rubika_admins(user_id,added_by,added_at) VALUES(?,?,?)",
                            (parts[1], uid, datetime.now(timezone.utc).isoformat()))
            send(MAIN_TOKEN, chat_id, "✅ ادمین اضافه شد.")
        else:
            send(MAIN_TOKEN, chat_id, "فرمت: /addadmin شناسه")
        return
    if text.startswith("/removeadmin") and uid in ROOT_ADMINS:
        parts = text.split()
        if len(parts) == 2 and parts[1] not in ROOT_ADMINS:
            with db() as con:
                con.execute("DELETE FROM rubika_admins WHERE user_id=?", (parts[1],))
            send(MAIN_TOKEN, chat_id, "✅ ادمین حذف شد.")
        return

    if button_id == "rb_share":
        if not is_admin(uid):
            send(MAIN_TOKEN, chat_id, "⛔ ساخت لینک فقط مخصوص ادمین‌های ربات است.")
            return
        send(MAIN_TOKEN, chat_id, "روش ساخت لینک را انتخاب کن:", [
            [("rb_single", "📄 ارسال تکی")], [("rb_bulk", "📚 ارسال چندفایلی")],
            [("rb_cancel", "❌ لغو")]
        ])
        return
    if button_id in ("rb_single", "rb_bulk"):
        if not is_admin(uid):
            send(MAIN_TOKEN, chat_id, "⛔ دسترسی ندارید.")
            return
        token = secrets.token_urlsafe(9).replace("-", "").replace("_", "")[:12]
        with db() as con:
            con.execute("INSERT INTO rubika_bundles(token,owner_id,created_at,active) VALUES(?,?,?,1)",
                        (token, uid, datetime.now(timezone.utc).isoformat()))
        states[uid] = {"mode": "single" if button_id == "rb_single" else "bulk", "token": token}
        send(MAIN_TOKEN, chat_id, "فایل‌ها را ارسال کن. بعد از هر فایل می‌توانی ادامه بدهی یا ساخت لینک را تمام کنی.")
        return
    if button_id == "rb_finish":
        if not is_admin(uid):
            send(MAIN_TOKEN, chat_id, "⛔ دسترسی ندارید.")
            return
        finish_bundle(chat_id, uid)
        return
    if button_id == "rb_cancel":
        states.pop(uid, None)
        send(MAIN_TOKEN, chat_id, "عملیات لغو شد.")
        return
    if button_id == "rb_rates":
        send(MAIN_TOKEN, chat_id, rate_text())
        return
    if button_id == "rb_encrypt":
        states[uid] = {"mode": "encrypt"}
        send(MAIN_TOKEN, chat_id, "متنی را که می‌خواهی رمزنگاری شود ارسال کن.")
        return
    if button_id == "rb_admins":
        if not is_admin(uid):
            send(MAIN_TOKEN, chat_id, "⛔ دسترسی ندارید.")
            return
        with db() as con:
            admins = con.execute("SELECT user_id FROM rubika_admins ORDER BY user_id").fetchall()
        send(MAIN_TOKEN, chat_id, "ادمین‌ها:\n" + "\n".join(r["user_id"] for r in admins) +
             "\n\nبرای افزودن: /addadmin شناسه\nبرای حذف: /removeadmin شناسه")
        return

    if button_id == "rb_links":
        if not is_admin(uid):
            send(MAIN_TOKEN, chat_id, "⛔ دسترسی ندارید.")
            return
        with db() as con:
            links = con.execute("SELECT b.token,b.active,COUNT(i.id) AS n FROM rubika_bundles b LEFT JOIN rubika_bundle_items i ON i.token=b.token GROUP BY b.token ORDER BY b.created_at DESC LIMIT 25").fetchall()
        rows = [[("rb_disable_" + r["token"], ("🟢 " if r["active"] else "⚫ ") + r["token"] + " · " + str(r["n"]) + " فایل")] for r in links if r["active"]]
        send(MAIN_TOKEN, chat_id, "برای غیرفعال‌کردن لینک روی آن بزن:" if rows else "لینک فعالی وجود ندارد.", rows or [[("rb_home", "بازگشت")]])
        return
    if button_id.startswith("rb_disable_"):
        if not is_admin(uid):
            send(MAIN_TOKEN, chat_id, "⛔ دسترسی ندارید.")
            return
        token = button_id[len("rb_disable_"):]
        with db() as con:
            con.execute("UPDATE rubika_bundles SET active=0 WHERE token=?", (token,))
        send(MAIN_TOKEN, chat_id, "✅ لینک غیرفعال شد.")
        return
    if button_id == "rb_home":
        home(chat_id, uid)
        return
    state = states.get(uid)
    attached = msg.get("file") or (msg.get("sticker") or {}).get("file")
    if state and state.get("mode") in ("single", "bulk") and attached:
        if not is_admin(uid):
            states.pop(uid, None)
            send(MAIN_TOKEN, chat_id, "⛔ ساخت لینک فقط مخصوص ادمین‌های ربات است.")
            return
        file_id = attached.get("file_id")
        file_name = attached.get("file_name") or "rubika_file"
        if not file_id:
            send(MAIN_TOKEN, chat_id, "شناسه فایل از روبیکا دریافت نشد.")
            return
        try:
            stored_id = upload_to_storage(file_id, file_name)
            with db() as con:
                con.execute("INSERT INTO rubika_bundle_items(token,file_id,file_name,caption) VALUES(?,?,?,?)",
                            (state["token"], stored_id, file_name, text))
                count = con.execute("SELECT COUNT(*) FROM rubika_bundle_items WHERE token=?", (state["token"],)).fetchone()[0]
            if state["mode"] == "bulk":
                send(MAIN_TOKEN, chat_id, f"✅ فایل دریافت شد. تعداد: {count}", [
                    [("rb_finish", "✅ پایان و ساخت لینک")], [("rb_cancel", "❌ لغو")]
                ])
            else:
                send(MAIN_TOKEN, chat_id, f"✅ فایل شماره {count} دریافت شد. فایل دیگری هم داری؟", [
                    [("rb_more", "➕ بله، فایل بعدی")], [("rb_finish", "✅ خیر، ساخت لینک")],
                    [("rb_cancel", "❌ لغو")]
                ])
        except Exception:
            log.exception("Rubika file transfer failed")
            send(MAIN_TOKEN, chat_id, "⚠️ انتقال فایل به ربات ذخیره‌ساز ناموفق بود. ربات ذخیره‌ساز باید توسط ادمین Start شده باشد و شناسه ذخیره‌سازی درست باشد.")
        return
    if button_id == "rb_more":
        if is_admin(uid):
            send(MAIN_TOKEN, chat_id, "فایل بعدی را ارسال کن.")
        else:
            states.pop(uid, None)
            send(MAIN_TOKEN, chat_id, "⛔ دسترسی ندارید.")
        return
    if state and state.get("mode") == "encrypt" and text:
        if not fernet:
            send(MAIN_TOKEN, chat_id, "APP_SECRET تنظیم نشده است.")
            return
        code = secrets.token_urlsafe(9).replace("-", "").replace("_", "")[:12]
        encrypted = fernet.encrypt(text.encode()).decode()
        with db() as con:
            con.execute("INSERT INTO rubika_encrypted(code,encrypted_text,created_at) VALUES(?,?,?)",
                        (code, encrypted, datetime.now(timezone.utc).isoformat()))
        states.pop(uid, None)
        link = f"https://rubika.ir/{main_username}?start=m_{code}"
        send(MAIN_TOKEN, chat_id, f"🔐 پیام رمزنگاری شد. کد: {code}\nلینک خواندن: {link}")
        return
    if text.startswith("SELF-") and len(text) > 10:
        read_encrypted(chat_id, text[5:])
        return
    send(MAIN_TOKEN, chat_id, "از منوی ربات استفاده کن.")
    

def read_encrypted(chat_id, code):
    if not fernet:
        send(MAIN_TOKEN, chat_id, "APP_SECRET تنظیم نشده است.")
        return
    with db() as con:
        row = con.execute("SELECT encrypted_text FROM rubika_encrypted WHERE code=?", (code,)).fetchone()
    if not row:
        send(MAIN_TOKEN, chat_id, "کد رمزی معتبر نیست.")
        return
    try:
        plain = fernet.decrypt(row["encrypted_text"].encode()).decode()
        send(MAIN_TOKEN, chat_id, "📖 متن اصلی پیام:\n" + plain)
    except (InvalidToken, UnicodeDecodeError):
        send(MAIN_TOKEN, chat_id, "رمزگشایی ناموفق بود.")


async def poll(token, storage=False):
    offset = None
    while True:
        try:
            args = {"limit": 100}
            if offset:
                args["offset_id"] = offset
            result = await asyncio.to_thread(api, token, "getUpdates", args, 45)
            updates = result.get("updates", [])
            offset = result.get("next_offset_id", offset)
            for update in updates:
                try:
                    process_update(update, storage=storage)
                except Exception:
                    log.exception("Rubika update processing failed")
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Rubika polling failed (%s)", "storage" if storage else "main")
            await asyncio.sleep(5)
        await asyncio.sleep(POLL_SECONDS)


async def run():
    global main_username, storage_username
    if not MAIN_TOKEN and not STORE_TOKEN:
        return
    if not MAIN_TOKEN or not STORE_TOKEN:
        raise RuntimeError("برای فعال‌سازی روبیکا، هر دو RUBIKA_BOT_TOKEN و RUBIKA_STORAGE_TOKEN را وارد کن.")
    if not ROOT_ADMINS:
        raise RuntimeError("RUBIKA_ADMIN_IDS is required when Rubika bots are enabled.")
    if not STORE_CHAT_ID:
        raise RuntimeError("RUBIKA_STORAGE_CHAT_ID is required (Rubika admin chat/user GUID).")
    init_schema()
    main_info = await asyncio.to_thread(api, MAIN_TOKEN, "getMe")
    storage_info = await asyncio.to_thread(api, STORE_TOKEN, "getMe")
    main_bot = main_info.get("bot", main_info)
    storage_bot = storage_info.get("bot", storage_info)
    main_username = main_bot.get("username", "")
    storage_username = storage_bot.get("username", "")
    if not storage_username:
        raise RuntimeError("Could not read Rubika storage bot username from getMe.")
    log.info("Rubika main bot connected: @%s", main_username)
    log.info("Rubika storage bot connected: @%s", storage_username)
    await asyncio.gather(poll(MAIN_TOKEN, False), poll(STORE_TOKEN, True))
