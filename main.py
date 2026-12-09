import os
import re
import sqlite3
import secrets
import hashlib
import logging
from datetime import datetime, timezone
from html import escape

import requests
from bs4 import BeautifulSoup
from cryptography.fernet import Fernet, InvalidToken
from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ChatType, ParseMode
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler, MessageHandler,
    ChatMemberHandler, ContextTypes, filters
)

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("selfbot")

TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_IDS_RAW = os.getenv("ADMIN_IDS", os.getenv("ADMIN_ID", "")).strip()
ADMIN_IDS = {int(x.strip()) for x in ADMIN_IDS_RAW.split(",") if x.strip().isdigit()}
DB_PATH = os.getenv("DB_PATH", "data/bot.sqlite3").strip()
APP_SECRET = os.getenv("APP_SECRET", "").strip()
BOT_USERNAME = ""
TGJU_DOLLAR_URL = "https://www.tgju.org/profile/price_dollar_rl"
TGJU_GOLD_URL = "https://www.tgju.org/profile/geram18"

if not TOKEN:
    raise RuntimeError("BOT_TOKEN is required")
if not ADMIN_IDS:
    raise RuntimeError("ADMIN_IDS is required (comma-separated Telegram numeric user IDs)")
if not APP_SECRET:
    raise RuntimeError("APP_SECRET is required; generate a Fernet key and set it in Railway Variables")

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
        CREATE TABLE IF NOT EXISTS bundles(token TEXT PRIMARY KEY, owner_id INTEGER NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS bundle_items(id INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT NOT NULL, file_type TEXT NOT NULL, file_id TEXT NOT NULL, caption TEXT);
        CREATE TABLE IF NOT EXISTS groups(chat_id INTEGER PRIMARY KEY, title TEXT, added_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS encrypted_messages(code TEXT PRIMARY KEY, encrypted_text TEXT NOT NULL, created_at TEXT NOT NULL);
        """)
        con.execute("CREATE INDEX IF NOT EXISTS idx_bundle_items_token ON bundle_items(token)")


def now():
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def is_admin(user_id):
    return user_id in ADMIN_IDS


def home_keyboard(user_id):
    rows = [
        [InlineKeyboardButton("📁 ارسال فایل با لینک", callback_data="share"),
         InlineKeyboardButton("💱 نرخ ارز", callback_data="rates")],
        [InlineKeyboardButton("🔐 رمزی کردن پیام", callback_data="crypto")],
    ]
    if is_admin(user_id):
        rows.append([InlineKeyboardButton("📢 ارسال پیام به گروه‌ها", callback_data="broadcast")])
        rows.append([InlineKeyboardButton("⚙️ پنل ادمین", callback_data="admin")])
    return InlineKeyboardMarkup(rows)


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
        bundle = con.execute("SELECT token FROM bundles WHERE token=?", (token,)).fetchone()
        items = con.execute(
            "SELECT file_type,file_id,caption FROM bundle_items WHERE token=? ORDER BY id", (token,)
        ).fetchall()
    if not bundle or not items:
        await context.bot.send_message(chat_id, "❌ این لینک نامعتبره یا فایل‌ها در دسترس نیستن.")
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
        ("animation", "animation"), ("voice", "voice"), ("video_note", "video_note")
    ):
        obj = getattr(message, attr, None)
        if obj:
            return {"type": typ, "file_id": obj.file_id, "caption": caption}
    return None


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
        message = (
            "💱 <b>نرخ لحظه‌ای بازار</b>\n\n"
            f"🇺🇸 دلار آمریکا: <b>{dollar}</b> ریال\n"
            f"🪙 طلای ۱۸ عیار: <b>{gold}</b> ریال\n\n"
            f"🕒 زمان دریافت: {escape(now())}\n"
            "منبع: <a href=\"https://www.tgju.org/\">شبکه اطلاع‌رسانی طلا و ارز (TGJU)</a>\n"
            "<i>قیمت‌ها مطابق واحد ریال درج‌شده در TGJU هستند و ممکن است تغییر کنند.</i>"
        )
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
    await q.answer()
    data, uid = q.data, q.from_user.id

    if data == "home":
        context.user_data.pop("mode", None)
        context.user_data.pop("share_items", None)
        await show_home(update, context, edit=True)
    elif data == "share":
        context.user_data["mode"] = "share_wait"
        context.user_data["share_items"] = []
        await q.edit_message_text(
            "📁 عکس، فیلم، فایل یا پیام صوتی اول رو بفرست. بعد از هر فایل می‌پرسم فایل دیگه‌ای هم داری؟",
            reply_markup=back_keyboard()
        )
    elif data == "share_yes":
        context.user_data["mode"] = "share_wait"
        await q.edit_message_text("➕ فایل بعدی رو بفرست.", reply_markup=back_keyboard())
    elif data == "share_no":
        items = context.user_data.get("share_items", [])
        if not items:
            await q.edit_message_text("هنوز فایلی دریافت نکردم.", reply_markup=back_keyboard())
            return
        token = secrets.token_urlsafe(10).replace("-", "").replace("_", "")[:14]
        with db() as con:
            con.execute("INSERT INTO bundles(token,owner_id,created_at) VALUES(?,?,?)", (token, uid, now()))
            con.executemany(
                "INSERT INTO bundle_items(token,file_type,file_id,caption) VALUES(?,?,?,?)",
                [(token, item["type"], item["file_id"], item.get("caption")) for item in items]
            )
        link = f"https://t.me/{BOT_USERNAME}?start=f_{token}"
        context.user_data.pop("share_items", None)
        context.user_data.pop("mode", None)
        await q.edit_message_text(
            f"✅ <b>لینک فایل‌هات آماده شد!</b>\n\n<code>{link}</code>\n\n"
            "هرکس لینک رو باز کنه و Start بزنه، فایل‌ها براش ارسال می‌شن.",
            reply_markup=back_keyboard(), parse_mode=ParseMode.HTML
        )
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
        await q.edit_message_text(
            f"⚙️ <b>پنل ادمین</b>\n\n👥 کاربران ثبت‌شده: {users}\n"
            f"👨‍👩‍👧‍👦 گروه‌های ثبت‌شده: {groups}\n📁 لینک‌های فایل ساخته‌شده: {bundles}\n"
            f"🛡 تعداد ادمین‌های تنظیم‌شده: {len(ADMIN_IDS)}",
            reply_markup=back_keyboard(), parse_mode=ParseMode.HTML
        )


async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    if not msg or not update.effective_user:
        return
    chat = update.effective_chat
    uid = update.effective_user.id

    if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        return

    mode = context.user_data.get("mode")
    if mode == "share_wait":
        item = extract_file(msg)
        if not item:
            await msg.reply_text("لطفاً عکس، ویدیو، فایل، صدا یا پیام ویدیویی بفرست.")
            return
        context.user_data.setdefault("share_items", []).append(item)
        count = len(context.user_data["share_items"])
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("➕ آره، یکی دیگه هم هست", callback_data="share_yes"),
            InlineKeyboardButton("✅ نه، لینک رو بساز", callback_data="share_no")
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


async def show_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(f"🆔 شناسه عددی تلگرام شما: `{update.effective_user.id}`", parse_mode=ParseMode.MARKDOWN)


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.effective_message.reply_text("عملیات لغو شد.", reply_markup=home_keyboard(update.effective_user.id))


async def post_init(app: Application):
    global BOT_USERNAME
    me = await app.bot.get_me()
    BOT_USERNAME = me.username or ""
    log.info("Bot connected as @%s", BOT_USERNAME)


def main():
    init_db()
    app = Application.builder().token(TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("cancel", cancel))
    app.add_handler(CommandHandler("id", show_id))
    app.add_handler(ChatMemberHandler(on_my_chat_member, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, on_message))
    log.info("Bot is running...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
