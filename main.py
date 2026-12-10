import os
import re
import asyncio
import io
import signal
import sqlite3
import secrets
import hashlib
import logging
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from html import escape

import requests
from bs4 import BeautifulSoup
from cryptography.fernet import Fernet, InvalidToken
from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, InputFile
from telegram.constants import ChatType, ParseMode
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler, MessageHandler,
    ChatMemberHandler, ContextTypes, filters
)
import moderation
import rubika_bot

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("selfbot")

TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_IDS_RAW = os.getenv("ADMIN_IDS", os.getenv("ADMIN_ID", "")).strip()
ADMIN_IDS = {int(x.strip()) for x in ADMIN_IDS_RAW.split(",") if x.strip().isdigit()}
DB_PATH = os.getenv("DB_PATH", "data/bot.sqlite3").strip()
APP_SECRET = os.getenv("APP_SECRET", "").strip()
STORAGE_BOT_TOKEN = os.getenv("STORAGE_BOT_TOKEN", "").strip()
STORAGE_BOT_ID_RAW = os.getenv("STORAGE_BOT_ID", "").strip()
BOT_USERNAME = ""
STORAGE_BOT_USERNAME = ""
STORAGE_APP = None
STORAGE_CHAT_ID = min(ADMIN_IDS) if ADMIN_IDS else None
TGJU_DOLLAR_URL = "https://www.tgju.org/profile/price_dollar_rl"
TGJU_GOLD_URL = "https://www.tgju.org/profile/geram18"

if not TOKEN:
    raise RuntimeError("BOT_TOKEN is required")
if not ADMIN_IDS:
    raise RuntimeError("ADMIN_IDS is required (comma-separated Telegram numeric user IDs)")
if not APP_SECRET:
    raise RuntimeError("APP_SECRET is required; generate a Fernet key and set it in Railway Variables")
if not STORAGE_BOT_TOKEN or not STORAGE_BOT_ID_RAW.isdigit():
    raise RuntimeError("STORAGE_BOT_TOKEN and numeric STORAGE_BOT_ID are required")
STORAGE_BOT_ID = int(STORAGE_BOT_ID_RAW)

try:
    FERNET = Fernet(APP_SECRET.encode())
except Exception as exc:
    raise RuntimeError("APP_SECRET is invalid. Generate it with Fernet.generate_key().") from exc


def db():
    folder = os.path.dirname(DB_PATH)
    if folder:
        os.makedirs(folder, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users(user_id INTEGER PRIMARY KEY, first_seen TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS bot_admins(user_id INTEGER PRIMARY KEY, added_by INTEGER NOT NULL, added_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS bundles(token TEXT PRIMARY KEY, owner_id INTEGER NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS bundle_items(id INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT NOT NULL, file_type TEXT NOT NULL, file_id TEXT NOT NULL, caption TEXT);
        CREATE TABLE IF NOT EXISTS groups(chat_id INTEGER PRIMARY KEY, title TEXT, added_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS encrypted_messages(code TEXT PRIMARY KEY, encrypted_text TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS group_managers(chat_id INTEGER,user_id INTEGER,added_by INTEGER,added_at TEXT,PRIMARY KEY(chat_id,user_id));
        CREATE TABLE IF NOT EXISTS group_members(chat_id INTEGER,user_id INTEGER,joined_at TEXT,PRIMARY KEY(chat_id,user_id));
        CREATE TABLE IF NOT EXISTS group_stats(chat_id INTEGER,user_id INTEGER,total INTEGER DEFAULT 0,today INTEGER DEFAULT 0,day TEXT,PRIMARY KEY(chat_id,user_id));
        CREATE TABLE IF NOT EXISTS group_settings(chat_id INTEGER PRIMARY KEY,anti_link INTEGER DEFAULT 0,anti_spam INTEGER DEFAULT 0,welcome INTEGER DEFAULT 1);
        """)
        moderation.init_schema(con)
        for admin_id in ADMIN_IDS:
            con.execute("INSERT OR IGNORE INTO bot_admins(user_id,added_by,added_at) VALUES(?,?,?)", (admin_id, admin_id, now()))
        try:
            con.execute("ALTER TABLE bundle_items ADD COLUMN storage_file_id TEXT")
        except sqlite3.OperationalError:
            pass
        try:
            con.execute("ALTER TABLE bundles ADD COLUMN active INTEGER NOT NULL DEFAULT 1")
        except sqlite3.OperationalError:
            pass
        con.execute("CREATE INDEX IF NOT EXISTS idx_bundle_items_token ON bundle_items(token)")
        try:
            con.execute("ALTER TABLE group_settings ADD COLUMN anti_spam INTEGER NOT NULL DEFAULT 0")
        except sqlite3.OperationalError:
            pass
        for column, definition in (("lock_at", "TEXT"), ("unlock_at", "TEXT"), ("schedule_enabled", "INTEGER NOT NULL DEFAULT 0")):
            try:
                con.execute(f"ALTER TABLE group_settings ADD COLUMN {column} {definition}")
            except sqlite3.OperationalError:
                pass


def now():
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def is_admin(user_id):
    if not user_id:
        return False
    with db() as con:
        return con.execute("SELECT 1 FROM bot_admins WHERE user_id=?", (user_id,)).fetchone() is not None


def home_keyboard(user_id):
    rows = [
        [InlineKeyboardButton("💱 نرخ ارز", callback_data="rates")],
        [InlineKeyboardButton("🔐 رمزی کردن پیام", callback_data="crypto")],
    ]
    if is_admin(user_id):
        rows.insert(0, [InlineKeyboardButton("📁 ساخت لینک فایل", callback_data="share")])
        rows.append([InlineKeyboardButton("📢 ارسال پیام به گروه‌ها", callback_data="broadcast")])
        rows.append([InlineKeyboardButton("⚙️ پنل ادمین", callback_data="admin")])
    return InlineKeyboardMarkup(rows)


def share_keyboard(user_id):
    rows = [
        [InlineKeyboardButton("📄 ارسال تکی", callback_data="share_single")],
        [InlineKeyboardButton("📚 ارسال همگانی", callback_data="share_bulk")],
    ]
    if is_admin(user_id):
        rows.append([InlineKeyboardButton("🔗 لینک‌های ساخته‌شده", callback_data="share_list")])
    rows.extend([
        [InlineKeyboardButton("🤖 شروع ربات ذخیره‌ساز", url=f"https://t.me/{STORAGE_BOT_USERNAME}")],
        [InlineKeyboardButton("⬅️ بازگشت", callback_data="home")],
    ])
    return InlineKeyboardMarkup(rows)


def share_links_keyboard(rows):
    buttons = []
    for row in rows:
        status = "🟢" if row["active"] else "⚫"
        buttons.append([InlineKeyboardButton(
            f"{status} {row['token']} · {row['file_count']} فایل",
            callback_data=f"share_view:{row['token']}"
        )])
    buttons.append([InlineKeyboardButton("⬅️ بخش ساخت لینک", callback_data="share")])
    return InlineKeyboardMarkup(buttons)


def back_keyboard(target="home"):
    return InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ بازگشت", callback_data=target)]])


async def show_home(update, context, edit=False):
    text = (
        "✨ <b>به ربات خوش اومدی</b>\n\n"
        "از پنل زیر یکی از خدمات رو انتخاب کن."
    )
    if edit and update.callback_query:
        await update.callback_query.edit_message_text(
            text, reply_markup=home_keyboard(update.effective_user.id), parse_mode=ParseMode.HTML
        )
    else:
        await update.effective_message.reply_text(
            text, reply_markup=home_keyboard(update.effective_user.id), parse_mode=ParseMode.HTML
        )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if update.effective_chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        bot_member = await context.bot.get_chat_member(update.effective_chat.id, (await context.bot.get_me()).id)
        if bot_member.status == "administrator":
            with db() as con:
                con.execute("INSERT OR REPLACE INTO groups(chat_id,title,added_at) VALUES(?,?,?)",
                            (update.effective_chat.id, update.effective_chat.title or "Group", now()))
            await update.effective_message.reply_text("✅ این گروه ثبت شد. ادمین‌ها می‌تونن از پنل خصوصی ربات پیام گروهی بفرستن.")
        else:
            await update.effective_message.reply_text("برای ثبت گروه، اول ربات رو ادمین کن و بعد /start رو بفرست.")
        return
    with db() as con:
        con.execute("INSERT OR IGNORE INTO users(user_id, first_seen) VALUES(?,?)", (user.id, now()))
    if context.args and context.args[0].startswith("f_"):
        await deliver_bundle(update.effective_chat.id, context.args[0][2:], context)
        return
    if context.args and context.args[0].startswith("m_"):
        await read_encrypted_code(update.effective_chat.id, context.args[0][2:], context)
        return
    await show_home(update, context)


async def deliver_bundle(chat_id, token, context):
    with db() as con:
        bundle = con.execute("SELECT token,active FROM bundles WHERE token=?", (token,)).fetchone()
        items = con.execute(
            "SELECT file_type,file_id,caption FROM bundle_items WHERE token=? ORDER BY id", (token,)
        ).fetchall()
    if not bundle or not bundle["active"] or not items:
        await context.bot.send_message(chat_id, "❌ این لینک نامعتبره، غیرفعال شده یا فایل‌ها در دسترس نیستن.")
        return
    await context.bot.send_message(chat_id, "📥 فایل‌های این لینک در حال ارسال هستن:")
    for item in items:
        typ, fid, caption = item["file_type"], item["file_id"], item["caption"] or None
        try:
            sender = {
                "photo": context.bot.send_photo, "video": context.bot.send_video,
                "document": context.bot.send_document, "audio": context.bot.send_audio,
                "animation": context.bot.send_animation, "voice": context.bot.send_voice,
                "video_note": context.bot.send_video_note,
            }.get(typ)
            if sender:
                kwargs = {"chat_id": chat_id, "video_note": fid} if typ == "video_note" else {"chat_id": chat_id, typ: fid}
                if caption and typ != "video_note":
                    kwargs["caption"] = caption
                await sender(**kwargs)
        except Exception:
            log.exception("Could not deliver a shared file")
            await context.bot.send_message(chat_id, "⚠️ ارسال یکی از فایل‌ها انجام نشد.")
    await context.bot.send_message(chat_id, "✅ ارسال فایل‌ها تموم شد.")


def extract_file(message):
    caption = message.caption or ""
    if message.photo:
        return {"type": "photo", "file_id": message.photo[-1].file_id, "caption": caption}
    for attr, typ in (
        ("video", "video"), ("document", "document"), ("audio", "audio"),
        ("animation", "animation"), ("voice", "voice"), ("video_note", "video_note"), ("sticker", "sticker")
    ):
        obj = getattr(message, attr, None)
        if obj:
            return {"type": typ, "file_id": obj.file_id, "caption": caption, "file_name": getattr(obj, "file_name", None)}
    return None


async def store_file_in_storage(item, context):
    """Re-upload a primary-bot file through the storage bot so its file_id belongs to that bot."""
    if STORAGE_APP is None:
        raise RuntimeError("Storage bot is not initialized")
    source_file = await context.bot.get_file(item["file_id"])
    buffer = io.BytesIO()
    await source_file.download_to_memory(out=buffer)
    buffer.seek(0)
    kind = item["type"]
    filename = item.get("file_name") or f"shared_{kind}"
    upload = InputFile(buffer, filename=filename)
    sender = getattr(STORAGE_APP.bot, f"send_{kind}", None)
    if sender is None:
        raise ValueError(f"Unsupported media type: {kind}")
    kwargs = {"chat_id": STORAGE_CHAT_ID, kind: upload}
    if item.get("caption") and kind not in ("video_note", "sticker"):
        kwargs["caption"] = item["caption"]
    sent = await sender(**kwargs)
    media = getattr(sent, kind, None)
    if kind == "photo" and media:
        media = media[-1]
    if media is None or not getattr(media, "file_id", None):
        raise RuntimeError("Storage bot did not return a reusable file_id")
    return media.file_id


async def delete_storage_delivery(bot, chat_id, message_ids):
    await asyncio.sleep(30)
    for message_id in message_ids:
        try:
            await bot.delete_message(chat_id=chat_id, message_id=message_id)
        except Exception:
            log.info("Could not delete delivered storage message %s", message_id)


async def storage_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    payload = context.args[0] if context.args else ""
    if not payload.startswith("f_"):
        await update.effective_message.reply_text("برای دریافت فایل، لینک اختصاصی را باز کن و دکمه Start را بزن.")
        return
    token = payload[2:]
    with db() as con:
        bundle = con.execute("SELECT token,active FROM bundles WHERE token=?", (token,)).fetchone()
        items = con.execute(
            "SELECT file_type,storage_file_id,caption FROM bundle_items WHERE token=? ORDER BY id", (token,)
        ).fetchall()
    if not bundle or not bundle["active"] or not items or any(not row["storage_file_id"] for row in items):
        await context.bot.send_message(chat_id, "❌ این لینک نامعتبر است یا فایل‌های آن در دسترس نیستند.")
        return
    sent_ids = []
    methods = {
        "photo": context.bot.send_photo, "video": context.bot.send_video,
        "document": context.bot.send_document, "audio": context.bot.send_audio,
        "animation": context.bot.send_animation, "voice": context.bot.send_voice,
        "video_note": context.bot.send_video_note, "sticker": context.bot.send_sticker,
    }
    for item in items:
        kind = item["file_type"]
        sender = methods.get(kind)
        if sender is None:
            continue
        kwargs = {"chat_id": chat_id, kind: item["storage_file_id"]}
        if item["caption"] and kind not in ("video_note", "sticker"):
            kwargs["caption"] = item["caption"]
        try:
            sent = await sender(**kwargs)
            sent_ids.append(sent.message_id)
        except Exception:
            log.exception("Storage bot could not deliver item from bundle %s", token)
    if not sent_ids:
        await context.bot.send_message(chat_id, "⚠️ ارسال فایل‌ها انجام نشد.")
        return
    warning = await context.bot.send_message(
        chat_id,
        "تمام فایل‌ها را ذخیره کن! پیام‌های ارسال‌شده فقط تا ۳۰ ثانیه دیگر در این گفتگو باقی می‌مانند و سپس حذف می‌شوند."
    )
    sent_ids.append(warning.message_id)
    context.application.create_task(delete_storage_delivery(context.bot, chat_id, sent_ids))


def normalize_digits(value):
    return value.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))


def fetch_tgju_price(url):
    headers = {"User-Agent": "Mozilla/5.0 (compatible; SelfTelegramBot/1.0)"}
    response = requests.get(url, headers=headers, timeout=15)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")
    text = normalize_digits(soup.get_text(" ", strip=True))
    match = re.search(r"نرخ\s*فعلی\s*[:：]*\s*([0-9][0-9,]*(?:\.\d+)?)", text)
    if not match:
        # Some TGJU page versions expose the same value in the profile's current-price table.
        match = re.search(r"قیمت\s*زنده\s*[:：]*\s*([0-9][0-9,]*(?:\.\d+)?)", text)
    if not match:
        raise ValueError("TGJU price could not be parsed; page layout may have changed")
    price = match.group(1).replace(",", "")
    if not price or not any(ch.isdigit() for ch in price):
        raise ValueError("TGJU returned an empty price")
    return f"{int(float(price)):,}"


async def show_rates(chat_id, context):
    try:
        import asyncio
        dollar, gold = await asyncio.gather(
            asyncio.to_thread(fetch_tgju_price, TGJU_DOLLAR_URL),
            asyncio.to_thread(fetch_tgju_price, TGJU_GOLD_URL),
        )
        message = f"🇺🇸 دلار آمریکا: {dollar} ریال\\n🪙 طلای ۱۸ عیار: {gold} ریال"
        await context.bot.send_message(chat_id, message, parse_mode=ParseMode.HTML, disable_web_page_preview=True, reply_markup=back_keyboard())
    except Exception:
        log.exception("TGJU price fetch failed")
        await context.bot.send_message(
            chat_id,
            "⚠️ در حال حاضر دریافت قیمت از TGJU ممکن نیست. لطفاً کمی بعد دوباره امتحان کن.",
            reply_markup=back_keyboard(),
        )


async def read_encrypted_code(chat_id, code, context):
    with db() as con:
        row = con.execute("SELECT encrypted_text FROM encrypted_messages WHERE code=?", (code,)).fetchone()
    if not row:
        await context.bot.send_message(chat_id, "❌ کد رمزی معتبر نیست یا پیدا نشد.")
        return
    try:
        plain = FERNET.decrypt(row["encrypted_text"].encode()).decode()
        await context.bot.send_message(chat_id, "📖 <b>متن اصلی پیام:</b>\n\n" + escape(plain), parse_mode=ParseMode.HTML)
    except (InvalidToken, UnicodeDecodeError):
        await context.bot.send_message(chat_id, "❌ رمزگشایی انجام نشد؛ کلید امنیتی ربات تغییر کرده است.")


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data, uid = q.data, q.from_user.id
    if data.startswith(("modtoggle:","modhelp:")):
        await moderation.handle_callback(update,context); return
    if data.startswith(("gxlock:","gxunlock:","gxstatus:","gxtoggle:")):
        await group_buttons(update,context); return
    if data.startswith("share") and not is_admin(uid):
        await q.answer("⛔ بخش ساخت لینک فقط مخصوص ادمین‌های ربات است.", show_alert=True)
        return
    await q.answer()

    if data == "home":
        context.user_data.pop("mode", None)
        context.user_data.pop("share_items", None)
        context.user_data.pop("share_mode", None)
        await show_home(update, context, edit=True)
    elif data == "share":
        context.user_data.pop("mode", None)
        context.user_data.pop("share_items", None)
        context.user_data.pop("share_mode", None)
        await q.edit_message_text(
            "📁 <b>ساخت لینک اختصاصی</b>\nروش ارسال فایل‌ها رو انتخاب کن:",
            reply_markup=share_keyboard(uid), parse_mode=ParseMode.HTML
        )
    elif data in ("share_single", "share_bulk"):
        context.user_data["mode"] = "share_wait"
        context.user_data["share_items"] = []
        context.user_data["share_mode"] = "single" if data == "share_single" else "bulk"
        if data == "share_single":
            prompt = "📄 <b>ارسال تکی</b>\nیک فایل یا ویدیو بفرست. بعد از هر فایل می‌تونی ادامه بدی یا لینک رو بسازی."
        else:
            prompt = "📚 <b>ارسال همگانی</b>\nفایل‌ها یا ویدیوها رو یکی‌یکی یا به‌صورت Forward بفرست. وقتی تمام شد، دکمه پایان رو بزن."
        await q.edit_message_text(
            prompt + "\n\nفایل‌ها در ربات دوم ذخیره می‌شن. ادمین اصلی باید قبلاً ربات ذخیره‌ساز رو Start کرده باشه.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🤖 شروع ربات ذخیره‌ساز", url=f"https://t.me/{STORAGE_BOT_USERNAME}")],
                [InlineKeyboardButton("❌ انصراف", callback_data="share_cancel")],
            ]), parse_mode=ParseMode.HTML
        )
    elif data == "share_yes":
        context.user_data["mode"] = "share_wait"
        await q.edit_message_text("➕ فایل بعدی رو بفرست.", reply_markup=back_keyboard())
    elif data in ("share_no", "share_finish"):
        items = context.user_data.get("share_items", [])
        if not items:
            await q.edit_message_text("هنوز فایلی دریافت نکردم.", reply_markup=back_keyboard())
            return
        token = secrets.token_urlsafe(10).replace("-", "").replace("_", "")[:14]
        with db() as con:
            con.execute("INSERT INTO bundles(token,owner_id,created_at) VALUES(?,?,?)", (token, uid, now()))
            con.executemany(
                "INSERT INTO bundle_items(token,file_type,file_id,caption,storage_file_id) VALUES(?,?,?,?,?)",
                [(token, item["type"], item["file_id"], item.get("caption"), item.get("storage_file_id")) for item in items]
            )
        link = f"https://t.me/{STORAGE_BOT_USERNAME}?start=f_{token}"
        context.user_data.pop("share_items", None)
        context.user_data.pop("share_mode", None)
        context.user_data.pop("mode", None)
        await q.edit_message_text(
            f"✅ <b>لینک فایل‌هات آماده شد!</b>\n\n📦 تعداد فایل‌ها: <b>{len(items)}</b>\n🔗 <code>{link}</code>\n\n"
            "هرکس لینک رو باز کنه و Start بزنه، فایل‌ها از ربات دوم براش ارسال می‌شن.",
            reply_markup=share_keyboard(uid), parse_mode=ParseMode.HTML
        )
    elif data == "share_cancel":
        context.user_data.pop("share_items", None)
        context.user_data.pop("share_mode", None)
        context.user_data.pop("mode", None)
        await q.edit_message_text("عملیات ساخت لینک لغو شد.", reply_markup=share_keyboard(uid))
    elif data == "share_list":
        if not is_admin(uid):
            await q.answer("این بخش فقط برای ادمین‌هاست.", show_alert=True)
            return
        with db() as con:
            rows = con.execute(
                "SELECT b.token,b.active,COUNT(i.id) AS file_count FROM bundles b "
                "LEFT JOIN bundle_items i ON i.token=b.token GROUP BY b.token ORDER BY b.created_at DESC LIMIT 50"
            ).fetchall()
        if not rows:
            await q.edit_message_text("هنوز لینکی ساخته نشده.", reply_markup=share_keyboard(uid))
        else:
            await q.edit_message_text("🔗 <b>لینک‌های ساخته‌شده</b>\nبرای مشاهده یا غیرفعال‌کردن، یک لینک رو انتخاب کن:",
                                      reply_markup=share_links_keyboard(rows), parse_mode=ParseMode.HTML)
    elif data.startswith("share_view:"):
        if not is_admin(uid):
            await q.answer("دسترسی ندارید.", show_alert=True)
            return
        token = data.split(":", 1)[1]
        with db() as con:
            row = con.execute(
                "SELECT b.active,COUNT(i.id) AS file_count,COUNT(i.storage_file_id) AS stored_count FROM bundles b "
                "LEFT JOIN bundle_items i ON i.token=b.token WHERE b.token=? GROUP BY b.token", (token,)
            ).fetchone()
        if not row:
            await q.edit_message_text("این لینک پیدا نشد.", reply_markup=share_keyboard(uid))
            return
        target_username = STORAGE_BOT_USERNAME if row["stored_count"] == row["file_count"] and row["file_count"] else BOT_USERNAME
        link = f"https://t.me/{target_username}?start=f_{token}"
        status = "فعال 🟢" if row["active"] else "غیرفعال ⚫"
        buttons = []
        if row["active"]:
            buttons.append([InlineKeyboardButton("🗑 غیرفعال‌کردن لینک", callback_data=f"share_disable:{token}")])
        buttons.append([InlineKeyboardButton("⬅️ فهرست لینک‌ها", callback_data="share_list")])
        await q.edit_message_text(
            f"📦 <b>جزئیات لینک</b>\nکد: <code>{token}</code>\nتعداد فایل: {row['file_count']}\nوضعیت: {status}\n\n<code>{link}</code>",
            reply_markup=InlineKeyboardMarkup(buttons), parse_mode=ParseMode.HTML
        )
    elif data.startswith("share_disable:"):
        if not is_admin(uid):
            await q.answer("دسترسی ندارید.", show_alert=True)
            return
        token = data.split(":", 1)[1]
        with db() as con:
            con.execute("UPDATE bundles SET active=0 WHERE token=?", (token,))
        await q.edit_message_text("✅ لینک غیرفعال شد و دیگر فایل ارسال نمی‌کند.", reply_markup=share_keyboard(uid))
    elif data == "rates":
        await q.edit_message_text("⏳ دارم قیمت‌های به‌روز رو از TGJU دریافت می‌کنم...")
        await show_rates(q.message.chat_id, context)
    elif data == "crypto":
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔒 رمزی کردن پیام", callback_data="encrypt")],
            [InlineKeyboardButton("🔓 خواندن پیام رمزی", callback_data="decrypt")],
            [InlineKeyboardButton("⬅️ بازگشت", callback_data="home")]
        ])
        await q.edit_message_text("🔐 <b>بخش پیام رمزی</b>\nیکی از گزینه‌ها رو انتخاب کن:", reply_markup=kb, parse_mode=ParseMode.HTML)
    elif data == "encrypt":
        context.user_data["mode"] = "encrypt_wait"
        await q.edit_message_text("متنی رو که می‌خوای رمزی بشه بفرست.", reply_markup=back_keyboard("crypto"))
    elif data == "decrypt":
        context.user_data["mode"] = "decrypt_wait"
        await q.edit_message_text("کد یا متن رمزی‌ای که از ربات گرفتی رو بفرست.", reply_markup=back_keyboard("crypto"))
    elif data == "broadcast":
        if not is_admin(uid):
            await q.answer("این بخش فقط برای ادمین‌هاست.", show_alert=True)
            return
        context.user_data["mode"] = "broadcast_wait"
        await q.edit_message_text(
            "📢 پیام، عکس، ویدیو یا هر محتوایی که می‌خوای در گروه‌های ثبت‌شده منتشر بشه رو بفرست.\n"
            "قبل از ارسال، فهرست گروه‌ها و تأیید نهایی رو نشون می‌دم.",
            reply_markup=back_keyboard()
        )
    elif data.startswith("broadcast_confirm:"):
        if not is_admin(uid):
            return
        message_id = int(data.split(":", 1)[1])
        groups = list(context.user_data.get("broadcast_groups", []))
        await q.edit_message_text("⏳ ارسال پیام به گروه‌ها شروع شد...")
        ok, failed = 0, 0
        for chat_id in groups:
            try:
                await context.bot.copy_message(chat_id=chat_id, from_chat_id=uid, message_id=message_id)
                ok += 1
            except Exception:
                failed += 1
                log.exception("Broadcast failed for group %s", chat_id)
        context.user_data.pop("mode", None)
        context.user_data.pop("broadcast_groups", None)
        await context.bot.send_message(uid, f"✅ ارسال تمام شد.\nموفق: {ok}\nناموفق: {failed}", reply_markup=home_keyboard(uid))
    elif data == "broadcast_cancel":
        context.user_data.pop("mode", None)
        context.user_data.pop("broadcast_groups", None)
        await q.edit_message_text("ارسال گروهی لغو شد.", reply_markup=home_keyboard(uid))
    elif data == "admin":
        if not is_admin(uid):
            await q.answer("دسترسی ندارید.", show_alert=True)
            return
        with db() as con:
            users = con.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
            groups = con.execute("SELECT COUNT(*) AS n FROM groups").fetchone()["n"]
            bundles = con.execute("SELECT COUNT(*) AS n FROM bundles").fetchone()["n"]
            admins = con.execute("SELECT COUNT(*) AS n FROM bot_admins").fetchone()["n"]
        await q.edit_message_text(
            f"⚙️ <b>پنل ادمین</b>\n\n👥 کاربران ثبت‌شده: {users}\n"
            f"👨‍👩‍👧‍👦 گروه‌های ثبت‌شده: {groups}\n📁 لینک‌های فایل ساخته‌شده: {bundles}\n"
            f"🛡 تعداد ادمین‌ها: {admins}\n"
            "برای افزودن/حذف ادمین: /addadmin یا /removeadmin",
            reply_markup=back_keyboard(), parse_mode=ParseMode.HTML
        )


async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    if not msg or not update.effective_user:
        return
    chat = update.effective_chat
    uid = update.effective_user.id

    if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        await group_message(update,context)
        return

    mode = context.user_data.get("mode")
    if mode == "share_wait" and not is_admin(uid):
        context.user_data.pop("mode", None)
        context.user_data.pop("share_items", None)
        context.user_data.pop("share_mode", None)
        await msg.reply_text("⛔ بخش ساخت لینک فقط مخصوص ادمین‌های ربات است.")
        return
    if mode == "share_wait":
        item = extract_file(msg)
        if not item:
            await msg.reply_text("لطفاً عکس، ویدیو، فایل، صدا، استیکر یا پیام ویدیویی بفرست.")
            return
        try:
            item["storage_file_id"] = await store_file_in_storage(item, context)
        except Exception:
            log.exception("Could not store shared media through the secondary bot")
            kb = InlineKeyboardMarkup([[
                InlineKeyboardButton("🤖 باز کردن ربات ذخیره‌ساز", url=f"https://t.me/{STORAGE_BOT_USERNAME}")
            ]])
            await msg.reply_text(
                "⚠️ ذخیره فایل در ربات دوم انجام نشد. ادمین اصلی باید ربات ذخیره‌ساز را یک‌بار Start کند. "
                "همچنین فایل‌های بزرگ‌تر از محدودیت دانلود Bot API ممکن است پذیرفته نشوند.",
                reply_markup=kb
            )
            return
        context.user_data.setdefault("share_items", []).append(item)
        count = len(context.user_data["share_items"])
        if context.user_data.get("share_mode") == "bulk":
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ پایان دریافت فایل‌ها و ساخت لینک", callback_data="share_finish")],
                [InlineKeyboardButton("❌ انصراف", callback_data="share_cancel")],
            ])
            await msg.reply_text(
                f"✅ دریافت شد. تعداد فایل‌های این مجموعه: {count}\nمی‌تونی فایل‌های بعدی رو هم بفرستی؛ بعد از اتمام، دکمه پایان رو بزن.",
                reply_markup=kb
            )
        else:
            kb = InlineKeyboardMarkup([[
                InlineKeyboardButton("➕ آره، یکی دیگه هم هست", callback_data="share_yes"),
                InlineKeyboardButton("✅ نه، لینک رو بساز", callback_data="share_no")
            ],[
                InlineKeyboardButton("❌ انصراف", callback_data="share_cancel")
            ]])
            await msg.reply_text(f"✅ فایل شماره {count} دریافت شد.\nچیز دیگه‌ای هم می‌خوای بفرستی؟", reply_markup=kb)
        return

    if mode == "encrypt_wait":
        body = (msg.text or msg.caption or "").strip()
        if not body:
            await msg.reply_text("لطفاً متن ساده بفرست.")
            return
        code = secrets.token_urlsafe(9).replace("-", "").replace("_", "")[:12]
        encrypted = FERNET.encrypt(body.encode()).decode()
        with db() as con:
            con.execute("INSERT INTO encrypted_messages(code,encrypted_text,created_at) VALUES(?,?,?)",
                        (code, encrypted, now()))
        context.user_data.pop("mode", None)
        payload = f"SELF-{code}"
        link = f"https://t.me/{BOT_USERNAME}?start=m_{code}"
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("📖 خواندن پیام", url=link)]])
        await msg.reply_text(
            "🔐 <b>پیامت رمزی شد!</b>\n\n"
            f"<code>{payload}</code>\n\n"
            "این کد رو برای گیرنده بفرست. گیرنده می‌تونه کد رو در بخش «خواندن پیام رمزی» وارد کنه "
            "یا روی لینک زیر بزنه.\n"
            f"{escape(link)}",
            parse_mode=ParseMode.HTML, reply_markup=kb
        )
        return

    if mode == "decrypt_wait":
        raw = (msg.text or "").strip()
        code = raw.removeprefix("SELF-").strip()
        if code.startswith("https://t.me/") and "start=m_" in code:
            code = code.split("start=m_", 1)[1].split("&", 1)[0]
        if not re.fullmatch(r"[A-Za-z0-9_-]{6,30}", code):
            await msg.reply_text("کد معتبر نیست. کد را به شکل SELF-XXXXXXXX وارد کن.")
            return
        context.user_data.pop("mode", None)
        await read_encrypted_code(chat.id, code, context)
        return

    if mode == "broadcast_wait":
        if not is_admin(uid):
            context.user_data.pop("mode", None)
            return
        with db() as con:
            rows = con.execute("SELECT chat_id,title FROM groups ORDER BY title").fetchall()
        if not rows:
            await msg.reply_text("هنوز گروهی ثبت نشده. ربات رو به گروه اضافه کن و دسترسی ارسال پیام بده.")
            return
        context.user_data["broadcast_groups"] = [row["chat_id"] for row in rows]
        context.user_data["mode"] = "broadcast_confirm"
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(f"✅ ارسال به {len(rows)} گروه", callback_data=f"broadcast_confirm:{msg.message_id}")],
            [InlineKeyboardButton("❌ لغو", callback_data="broadcast_cancel")]
        ])
        await msg.reply_text(
            f"پیش‌نمایش پیام دریافت شد. این پیام برای {len(rows)} گروه ثبت‌شده ارسال می‌شه. تأیید می‌کنی؟",
            reply_markup=kb
        )
        return

    if msg.text and msg.text.startswith("/"):
        return
    await msg.reply_text("از دکمه‌های پنل زیر استفاده کن:", reply_markup=home_keyboard(uid))



TEHRAN = ZoneInfo("Asia/Tehran")
def group_kb(cid):
    return InlineKeyboardMarkup([[InlineKeyboardButton("🔒 قفل",callback_data=f"gxlock:{cid}"),InlineKeyboardButton("🔓 بازکردن",callback_data=f"gxunlock:{cid}")],[InlineKeyboardButton("🔗 ضد لینک",callback_data=f"gxtoggle:link:{cid}"),InlineKeyboardButton("🚫 ضد اسپم",callback_data=f"gxtoggle:spam:{cid}")],[InlineKeyboardButton("👋 خوشامدگویی",callback_data=f"gxtoggle:welcome:{cid}")],[InlineKeyboardButton("📊 وضعیت",callback_data=f"gxstatus:{cid}")]])
async def gowner(cid,uid,ctx):
    try:return (await ctx.bot.get_chat_member(cid,uid)).status=="creator"
    except Exception:return False
async def gadmin(cid,uid,ctx):
    if is_admin(uid):return True
    try:
        if (await ctx.bot.get_chat_member(cid,uid)).status in ("creator","administrator"):return True
    except Exception:pass
    with db() as con:return con.execute("SELECT 1 FROM group_managers WHERE chat_id=? AND user_id=?",(cid,uid)).fetchone() is not None
async def glock(cid,ctx,locked):
    from telegram import ChatPermissions
    p=ChatPermissions(can_send_messages=not locked,can_send_audios=not locked,can_send_documents=not locked,can_send_photos=not locked,can_send_videos=not locked,can_send_video_notes=not locked,can_send_voice_notes=not locked,can_send_polls=not locked,can_send_other_messages=not locked,can_add_web_page_previews=not locked)
    await ctx.bot.set_chat_permissions(cid,p)
    await ctx.bot.send_message(cid,"🔒 گروه قفل شد." if locked else "🔓 گروه باز شد.")
async def group_lock_cmd(update,ctx):
    if await gadmin(update.effective_chat.id,update.effective_user.id,ctx):
        try: await glock(update.effective_chat.id,ctx,True)
        except Exception: await update.effective_message.reply_text("ربات دسترسی محدود کردن اعضا ندارد.")
async def group_unlock_cmd(update,ctx):
    if await gadmin(update.effective_chat.id,update.effective_user.id,ctx):
        try: await glock(update.effective_chat.id,ctx,False)
        except Exception: await update.effective_message.reply_text("باز کردن گروه ناموفق بود.")

async def group_panel(update,ctx):
    ch=update.effective_chat
    if ch.type not in (ChatType.GROUP,ChatType.SUPERGROUP):return
    if not await gadmin(ch.id,update.effective_user.id,ctx):
        await update.effective_message.reply_text("⛔ فقط مدیران گروه.");return
    await update.effective_message.reply_text("⚙️ پنل مدیریت گروه",reply_markup=group_kb(ch.id))
async def group_time(update,ctx):
    from persiantools.jdatetime import JalaliDateTime
    from hijri_converter import Gregorian
    d=datetime.now(TEHRAN);h=Gregorian(d.year,d.month,d.day).to_hijri()
    await update.effective_message.reply_text(f"🕒 {d:%H:%M:%S}\nشمسی: {JalaliDateTime(d).strftime('%Y/%m/%d')}\nقمری: {h}\nمیلادی: {d:%Y/%m/%d}")
async def group_info(msg,target,cid):
    from persiantools.jdatetime import JalaliDateTime
    from hijri_converter import Gregorian
    with db() as con:
        s=con.execute("SELECT total,today,day FROM group_stats WHERE chat_id=? AND user_id=?",(cid,target.id)).fetchone()
        j=con.execute("SELECT joined_at FROM group_members WHERE chat_id=? AND user_id=?",(cid,target.id)).fetchone()
    joined="نامشخص؛ تاریخ عضویت قبلی ثبت نشده"
    if j and j["joined_at"]:
        d=datetime.fromisoformat(j["joined_at"]);joined=f"{d:%Y/%m/%d} / {JalaliDateTime(d).strftime('%Y/%m/%d')} / {Gregorian(d.year,d.month,d.day).to_hijri()}"
    await msg.reply_text(f"👤 {escape(target.full_name)}\nنام کاربری: @{target.username or 'ندارد'}\nشناسه عددی: <code>{target.id}</code>\nپروفایل: tg://user?id={target.id}\nکل پیام‌های ثبت‌شده: {s['total'] if s else 0}\nپیام امروز: {s['today'] if s and s['day']==datetime.now(TEHRAN).date().isoformat() else 0}\nعضویت میلادی/شمسی/قمری: {joined}",parse_mode=ParseMode.HTML)
async def group_message(update,ctx):
    m=update.effective_message;ch=update.effective_chat;u=update.effective_user
    if not m or not u or u.is_bot:return
    day=datetime.now(TEHRAN).date().isoformat()
    with db() as con:
        s=con.execute("SELECT total,day FROM group_stats WHERE chat_id=? AND user_id=?",(ch.id,u.id)).fetchone()
        if s and s["day"]==day:con.execute("UPDATE group_stats SET total=total+1,today=today+1 WHERE chat_id=? AND user_id=?",(ch.id,u.id))
        elif s:con.execute("UPDATE group_stats SET total=total+1,today=1,day=? WHERE chat_id=? AND user_id=?",(day,ch.id,u.id))
        else:con.execute("INSERT INTO group_stats(chat_id,user_id,total,today,day) VALUES(?,?,1,1,?)",(ch.id,u.id,day))
    if await moderation.process_group_message(update,ctx):
        return
    import time
    recent=ctx.application.bot_data.setdefault("recent_group_msgs",{})
    key=(ch.id,u.id); now_ts=time.time()
    recent[key]=[x for x in recent.get(key,[]) if now_ts-x<8]+[now_ts]
    with db() as con: flags=con.execute("SELECT anti_link,anti_spam FROM group_settings WHERE chat_id=?",(ch.id,)).fetchone()
    if flags and flags["anti_spam"] and len(recent[key])>5 and not await gadmin(ch.id,u.id,ctx):
        try: await m.delete()
        except Exception: pass
        return
    t=(m.text or m.caption or "").strip();low=t.lower()
    if low in ("زمان","time","/time"):await group_time(update,ctx);return
    if low in ("نرخ ارز","نرخ","قیمت","/rates"):await show_rates(ch.id,ctx);return
    if low in ("پنل","panel","/panel"):await group_panel(update,ctx);return
    if low in ("قفل گروه","lock"):
        if await gadmin(ch.id,u.id,ctx):
            try: await glock(ch.id,ctx,True)
            except Exception: await m.reply_text("ربات دسترسی محدود کردن اعضا ندارد.")
        return
    if low in ("باز کردن گروه","unlock"):
        if await gadmin(ch.id,u.id,ctx):
            try: await glock(ch.id,ctx,False)
            except Exception: await m.reply_text("باز کردن گروه ناموفق بود.")
        return
    if low.startswith("زمان‌بندی ") or low.startswith("زمانبندی "):
        if not await gadmin(ch.id,u.id,ctx): await m.reply_text("فقط مدیران گروه."); return
        parts=low.split()
        if len(parts)!=3 or not all(re.fullmatch(r"([01]?[0-9]|2[0-3]):[0-5][0-9]",x) for x in parts[1:]):
            await m.reply_text("فرمت: زمان‌بندی 22:00 08:00"); return
        with db() as con:
            con.execute("INSERT OR IGNORE INTO group_settings(chat_id) VALUES(?)",(ch.id,))
            con.execute("UPDATE group_settings SET lock_at=?,unlock_at=?,schedule_enabled=1 WHERE chat_id=?",(parts[1],parts[2],ch.id))
        await m.reply_text("✅ زمان‌بندی ذخیره شد؛ ساعت ایران. برای لغو: لغو زمان‌بندی")
        return
    if low=="لغو زمان‌بندی":
        if not await gadmin(ch.id,u.id,ctx): return
        with db() as con: con.execute("UPDATE group_settings SET schedule_enabled=0 WHERE chat_id=?",(ch.id,))
        await m.reply_text("زمان‌بندی لغو شد."); return
    with db() as con: setting=con.execute("SELECT anti_link FROM group_settings WHERE chat_id=?",(ch.id,)).fetchone()
    if setting and setting["anti_link"] and re.search(r"(https?://|t\\.me/|www\\.)",t,re.I) and not await gadmin(ch.id,u.id,ctx):
        try: await m.delete()
        except Exception: pass
        return
    if flags and flags["anti_link"] and re.search(r"(https?://|t\\.me/|www\\.)",t,re.I) and not await gadmin(ch.id,u.id,ctx):
        try: await m.delete()
        except Exception: pass
        return
    if not m.reply_to_message or not m.reply_to_message.from_user:return
    target=m.reply_to_message.from_user
    if low in ("اطلاعات","info","مشخصات","تاریخ عضویت","join"):await group_info(m,target,ch.id);return
    owner=await gowner(ch.id,u.id,ctx);admin=await gadmin(ch.id,u.id,ctx)
    if low in ("تنظیم مدیر","setadmin"):
        if not owner:await m.reply_text("فقط مالک گروه می‌تواند مدیر تعیین کند.");return
        if target.is_bot or target.id==u.id:
            await m.reply_text("این کاربر قابل انتخاب نیست."); return
        try:
            await ctx.bot.promote_chat_member(ch.id,target.id,can_manage_chat=True,can_delete_messages=True,can_manage_video_chats=True,can_restrict_members=True,can_promote_members=False,can_change_info=True,can_invite_users=True,can_pin_messages=True,can_post_stories=True,can_edit_stories=True,can_delete_stories=True)
            with db() as con:con.execute("INSERT OR REPLACE INTO group_managers VALUES(?,?,?,?)",(ch.id,target.id,u.id,now()))
            await m.reply_text("✅ کاربر در همین گروه مدیر شد و دسترسی‌های مدیریتی گروه را گرفت.")
        except Exception:
            await m.reply_text("تعیین مدیر انجام نشد؛ ربات باید دسترسی افزودن مدیر داشته باشد و رتبه‌اش از کاربر بالاتر باشد.")
        return
    if low in ("عزل مدیر","removeadmin"):
        if not owner:await m.reply_text("فقط مالک گروه.");return
        with db() as con:con.execute("DELETE FROM group_managers WHERE chat_id=? AND user_id=?",(ch.id,target.id))
        try: await ctx.bot.promote_chat_member(ch.id,target.id,can_manage_chat=False,can_delete_messages=False,can_manage_video_chats=False,can_restrict_members=False,can_promote_members=False,can_change_info=False,can_invite_users=False,can_pin_messages=False)
        except Exception: pass
        await m.reply_text("رتبه مدیر برداشته شد.");return
    if not admin:return
    if low in ("قفل گروه","lock","/lock"): 
        try:await glock(ch.id,ctx,True)
        except Exception:await m.reply_text("ربات به دسترسی محدود کردن اعضا نیاز دارد.")
    elif low in ("باز کردن گروه","unlock","/unlock"):
        try:await glock(ch.id,ctx,False)
        except Exception:await m.reply_text("باز کردن گروه ناموفق بود.")
    elif low in ("بن","اخراج","کیک","kick","ban"):
        try:
            await ctx.bot.ban_chat_member(ch.id,target.id)
            if low in ("اخراج","کیک","kick"):await ctx.bot.unban_chat_member(ch.id,target.id)
            await m.reply_text("✅ کاربر از گروه اخراج شد.")
        except Exception:await m.reply_text("اخراج انجام نشد؛ دسترسی ربات یا رتبه کاربر را بررسی کن.")
    elif low=="سکوت" or low.startswith("سکوت ") or low=="mute":
        from telegram import ChatPermissions
        parts=low.split();mins=int(parts[1]) if len(parts)>1 and parts[1].isdigit() else 0
        until=datetime.now(timezone.utc)+timedelta(minutes=min(mins,525600)) if mins else None
        try:
            await ctx.bot.restrict_chat_member(ch.id,target.id,ChatPermissions(can_send_messages=False),until_date=until)
            await m.reply_text("🔇 سکوت شد." if not mins else f"🔇 سکوت برای {mins} دقیقه اعمال شد.")
        except Exception:await m.reply_text("سکوت انجام نشد.")
    elif low in ("حذف سکوت","رفع سکوت","unmute"):
        from telegram import ChatPermissions
        p=ChatPermissions(can_send_messages=True,can_send_audios=True,can_send_documents=True,can_send_photos=True,can_send_videos=True,can_send_video_notes=True,can_send_voice_notes=True,can_send_polls=True,can_send_other_messages=True,can_add_web_page_previews=True)
        try:await ctx.bot.restrict_chat_member(ch.id,target.id,p);await m.reply_text("🔊 سکوت برداشته شد.")
        except Exception:await m.reply_text("رفع سکوت انجام نشد.")
async def group_schedule_loop(app):
    import asyncio
    while True:
        try:
            nowtime=datetime.now(TEHRAN).strftime("%H:%M")
            with db() as con: rows=con.execute("SELECT chat_id,lock_at,unlock_at FROM group_settings WHERE schedule_enabled=1").fetchall()
            for row in rows:
                try:
                    if row["lock_at"]==nowtime: await glock(row["chat_id"],app,True)
                    if row["unlock_at"]==nowtime: await glock(row["chat_id"],app,False)
                except Exception: log.exception("scheduled group lock failed")
        except Exception: log.exception("schedule loop failed")
        await asyncio.sleep(30)

async def group_join(update,ctx):
    x=update.chat_member
    if x and x.new_chat_member.status in ("member","restricted","administrator") and x.old_chat_member.status in ("left","kicked"):
        with db() as con:con.execute("INSERT OR REPLACE INTO group_members VALUES(?,?,?)",(x.chat.id,x.new_chat_member.user.id,x.date.astimezone(TEHRAN).isoformat()))
        with db() as con:r=con.execute("SELECT welcome FROM group_settings WHERE chat_id=?",(x.chat.id,)).fetchone()
        if not r or r["welcome"]:
            try: await moderation.welcome_message(x.chat.id,x.new_chat_member.user,x.chat,ctx)
            except Exception: log.exception("Welcome message failed")
async def group_buttons(update,ctx):
    q=update.callback_query;p=q.data.split(":");cid=int(p[-1])
    if not await gadmin(cid,q.from_user.id,ctx):await q.answer("دسترسی ندارید",show_alert=True);return
    await q.answer()
    if p[0]=="gxlock":await glock(cid,ctx,True)
    elif p[0]=="gxunlock":await glock(cid,ctx,False)
    elif p[0]=="gxstatus":
        with db() as con:
            a=con.execute("SELECT COUNT(*) n FROM group_members WHERE chat_id=?",(cid,)).fetchone()["n"]
            b=con.execute("SELECT COUNT(*) n FROM group_managers WHERE chat_id=?",(cid,)).fetchone()["n"]
        await q.message.reply_text(f"اعضای ثبت‌شده: {a}\nمدیران اختصاصی: {b}")
    elif p[0]=="gxtoggle":
        col={"link":"anti_link","spam":"anti_spam","welcome":"welcome"}.get(p[1])
        with db() as con:
            con.execute("INSERT OR IGNORE INTO group_settings(chat_id) VALUES(?)",(cid,))
            con.execute(f"UPDATE group_settings SET {col}=1-{col} WHERE chat_id=?",(cid,))
            v=con.execute(f"SELECT {col} FROM group_settings WHERE chat_id=?",(cid,)).fetchone()[0]
        await q.message.reply_text("فعال شد." if v else "غیرفعال شد.")


async def on_my_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    member = update.my_chat_member
    if not chat or chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return
    status = member.new_chat_member.status
    with db() as con:
        if status == "administrator":
            con.execute("INSERT OR REPLACE INTO groups(chat_id,title,added_at) VALUES(?,?,?)",
                        (chat.id, chat.title or "Group", now()))
        elif status in ("member", "restricted", "left", "kicked"):
            con.execute("DELETE FROM groups WHERE chat_id=?", (chat.id,))


async def add_admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMIN_IDS:
        await update.effective_message.reply_text("⛔ فقط ادمین اصلی می‌تواند ادمین جدید اضافه کند.")
        return
    if len(context.args) != 1 or not context.args[0].isdigit():
        await update.effective_message.reply_text("فرمت صحیح: /addadmin 123456789")
        return
    target_id = int(context.args[0])
    with db() as con:
        con.execute("INSERT OR IGNORE INTO bot_admins(user_id,added_by,added_at) VALUES(?,?,?)",
                    (target_id, update.effective_user.id, now()))
    await update.effective_message.reply_text(f"✅ کاربر <code>{target_id}</code> به ادمین‌های ربات اضافه شد.", parse_mode=ParseMode.HTML)


async def remove_admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMIN_IDS:
        await update.effective_message.reply_text("⛔ فقط ادمین اصلی می‌تواند ادمین حذف کند.")
        return
    if len(context.args) != 1 or not context.args[0].isdigit():
        await update.effective_message.reply_text("فرمت صحیح: /removeadmin 123456789")
        return
    target_id = int(context.args[0])
    if target_id in ADMIN_IDS:
        await update.effective_message.reply_text("ادمین اصلی از طریق دستور قابل حذف نیست.")
        return
    with db() as con:
        con.execute("DELETE FROM bot_admins WHERE user_id=?", (target_id,))
    await update.effective_message.reply_text(f"✅ دسترسی ادمین <code>{target_id}</code> حذف شد.", parse_mode=ParseMode.HTML)


async def show_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(f"🆔 شناسه عددی تلگرام شما: `{update.effective_user.id}`", parse_mode=ParseMode.MARKDOWN)


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.effective_message.reply_text("عملیات لغو شد.", reply_markup=home_keyboard(update.effective_user.id))


async def post_init(app: Application):
    global BOT_USERNAME
    me = await app.bot.get_me()
    BOT_USERNAME = me.username or ""
    app.bot_data["root_admin_ids"] = ADMIN_IDS
    log.info("Bot connected as @%s", BOT_USERNAME)
    app.create_task(group_schedule_loop(app))


async def rates_command(update, context):
    await show_rates(update.effective_chat.id, context)


async def run_applications():
    global STORAGE_APP, BOT_USERNAME, STORAGE_BOT_USERNAME
    init_db()
    app = Application.builder().token(TOKEN).build()
    STORAGE_APP = Application.builder().token(STORAGE_BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("cancel", cancel))
    app.add_handler(CommandHandler("id", show_id))
    app.add_handler(CommandHandler("addadmin", add_admin_command))
    app.add_handler(CommandHandler("removeadmin", remove_admin_command))
    app.add_handler(CommandHandler("panel", group_panel))
    app.add_handler(CommandHandler("time", group_time))
    app.add_handler(CommandHandler("rates", rates_command))
    app.add_handler(CommandHandler("lock", group_lock_cmd))
    app.add_handler(CommandHandler("unlock", group_unlock_cmd))
    app.add_handler(ChatMemberHandler(group_join, ChatMemberHandler.CHAT_MEMBER))
    app.add_handler(ChatMemberHandler(on_my_chat_member, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, on_message))
    STORAGE_APP.add_handler(CommandHandler("start", storage_start))

    await app.initialize()
    await STORAGE_APP.initialize()
    primary_me = await app.bot.get_me()
    storage_me = await STORAGE_APP.bot.get_me()
    if storage_me.id != STORAGE_BOT_ID:
        raise RuntimeError(
            f"STORAGE_BOT_ID mismatch: configured {STORAGE_BOT_ID}, token belongs to {storage_me.id}"
        )
    BOT_USERNAME = primary_me.username or ""
    STORAGE_BOT_USERNAME = storage_me.username or ""
    app.bot_data["root_admin_ids"] = ADMIN_IDS
    log.info("Main bot connected as @%s", BOT_USERNAME)
    log.info("Storage bot connected as @%s", STORAGE_BOT_USERNAME)

    await app.start()
    await STORAGE_APP.start()
    app.create_task(group_schedule_loop(app))
    await app.updater.start_polling(allowed_updates=Update.ALL_TYPES)
    await STORAGE_APP.updater.start_polling(allowed_updates=Update.ALL_TYPES)
    rubika_task = asyncio.create_task(rubika_bot.run(), name="rubika-bots")
    log.info("Telegram bots are running; Rubika integration task started.")
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except (NotImplementedError, RuntimeError):
            pass
    try:
        await stop_event.wait()
    finally:
        rubika_task.cancel()
        try:
            await rubika_task
        except asyncio.CancelledError:
            pass
        await app.updater.stop()
        await STORAGE_APP.updater.stop()
        await app.stop()
        await STORAGE_APP.stop()
        await app.shutdown()
        await STORAGE_APP.shutdown()


def main():
    asyncio.run(run_applications())


if __name__ == "__main__":
    main()
