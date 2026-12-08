import os
import re
import sqlite3
import secrets
import string
import random
from datetime import datetime, timezone
from html import escape

from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler, MessageHandler,
    ContextTypes, filters
)

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "0") or 0)
DB_PATH = os.getenv("DB_PATH", "bot_data.sqlite3")
BOT_USERNAME = ""

if not TOKEN:
    raise RuntimeError("BOT_TOKEN is required")
if not ADMIN_ID:
    raise RuntimeError("ADMIN_ID is required")

def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con

def init_db():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS notes(
            user_id INTEGER NOT NULL, note_id INTEGER PRIMARY KEY AUTOINCREMENT,
            body TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS bundles(
            token TEXT PRIMARY KEY, owner_id INTEGER NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS bundle_items(
            id INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT NOT NULL,
            file_type TEXT NOT NULL, file_id TEXT NOT NULL, caption TEXT
        );
        CREATE TABLE IF NOT EXISTS users(
            user_id INTEGER PRIMARY KEY, first_seen TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS tickets(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
            body TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL
        );
        """)

def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def is_admin(user_id):
    return user_id == ADMIN_ID

def main_keyboard(user_id=None):
    rows = [
        [InlineKeyboardButton("🎮 بازی‌ها", callback_data="games"),
         InlineKeyboardButton("🆘 پشتیبانی", callback_data="support")],
        [InlineKeyboardButton("📝 دفترچه یادداشت", callback_data="notes"),
         InlineKeyboardButton("🔤 ابزار متن", callback_data="texttools")],
        [InlineKeyboardButton("🔐 رمزساز", callback_data="password"),
         InlineKeyboardButton("📦 ارسال فایل با لینک", callback_data="share")],
        [InlineKeyboardButton("ℹ️ راهنما", callback_data="help")]
    ]
    if user_id == ADMIN_ID:
        rows.append([InlineKeyboardButton("⚙️ پنل مدیریت", callback_data="admin")])
    return InlineKeyboardMarkup(rows)

def back_keyboard():
    return InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ بازگشت به پنل", callback_data="home")]])

async def show_home(update: Update, context: ContextTypes.DEFAULT_TYPE, edit=False):
    text = (
        "✨ <b>به پنل همه‌کاره خوش اومدی</b>\n\n"
        "از دکمه‌های زیر استفاده کن. همه ابزارها در همین ربات در دسترسن."
    )
    if update.callback_query and edit:
        await update.callback_query.edit_message_text(text, reply_markup=main_keyboard(update.effective_user.id), parse_mode=ParseMode.HTML)
    else:
        await update.effective_message.reply_text(text, reply_markup=main_keyboard(update.effective_user.id), parse_mode=ParseMode.HTML)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    with db() as con:
        con.execute("INSERT OR IGNORE INTO users(user_id, first_seen) VALUES(?,?)", (user.id, now()))
    if context.args and context.args[0].startswith("f_"):
        token = context.args[0][2:]
        await deliver_bundle(update.effective_chat.id, token, context)
        return
    await show_home(update, context)

async def deliver_bundle(chat_id, token, context):
    with db() as con:
        bundle = con.execute("SELECT token FROM bundles WHERE token=?", (token,)).fetchone()
        items = con.execute("SELECT file_type,file_id,caption FROM bundle_items WHERE token=? ORDER BY id", (token,)).fetchall()
    if not bundle or not items:
        await context.bot.send_message(chat_id, "❌ این لینک نامعتبره یا فایل‌هاش دیگه در دسترس نیستن.")
        return
    await context.bot.send_message(chat_id, "📥 فایل‌های این لینک برات ارسال می‌شن:")
    for item in items:
        typ, fid, caption = item["file_type"], item["file_id"], item["caption"]
        try:
            if typ == "photo":
                await context.bot.send_photo(chat_id, fid, caption=caption or None)
            elif typ == "video":
                await context.bot.send_video(chat_id, fid, caption=caption or None)
            elif typ == "document":
                await context.bot.send_document(chat_id, fid, caption=caption or None)
            elif typ == "audio":
                await context.bot.send_audio(chat_id, fid, caption=caption or None)
            elif typ == "animation":
                await context.bot.send_animation(chat_id, fid, caption=caption or None)
            elif typ == "voice":
                await context.bot.send_voice(chat_id, fid, caption=caption or None)
        except Exception:
            await context.bot.send_message(chat_id, "⚠️ ارسال یکی از فایل‌ها انجام نشد.")
    await context.bot.send_message(chat_id, "✅ ارسال فایل‌ها تموم شد.")

async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    data = q.data
    uid = q.from_user.id

    if data == "home":
        context.user_data.clear()
        await show_home(update, context, edit=True)
    elif data == "games":
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🎲 تاس", callback_data="game_dice"),
             InlineKeyboardButton("🧠 حدس عدد", callback_data="game_guess")],
            [InlineKeyboardButton("🔥 حقیقت یا جرئت", callback_data="game_truth")],
            [InlineKeyboardButton("⬅️ بازگشت", callback_data="home")]
        ])
        await q.edit_message_text("🎮 <b>بخش بازی‌ها</b>\nیکی از بازی‌ها رو انتخاب کن:", reply_markup=kb, parse_mode=ParseMode.HTML)
    elif data == "game_dice":
        await q.edit_message_text("🎲 نتیجه تاس: " + str(random.randint(1, 6)), reply_markup=back_keyboard())
    elif data == "game_guess":
        number = random.randint(1, 20)
        context.user_data["guess_number"] = number
        context.user_data["mode"] = "guess"
        await q.edit_message_text("🧠 یه عدد بین ۱ تا ۲۰ حدس بزن و همین‌جا بفرست.", reply_markup=back_keyboard())
    elif data == "game_truth":
        truth = ["آخرین باری که خندیدی کی بود؟", "از چه چیزی بیشتر از همه می‌ترسی؟", "خجالت‌آورترین اتفاقی که برات افتاده چی بوده؟"]
        dare = ["یک ایموجی که حالت رو توصیف می‌کنه بفرست.", "تا یک دقیقه فقط با ایموجی جواب بده.", "اسم یک آهنگ موردعلاقه‌ات رو بگو."]
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("💬 حقیقت", callback_data="truth"),
                                    InlineKeyboardButton("🔥 جرئت", callback_data="dare")],
                                  [InlineKeyboardButton("⬅️ بازگشت", callback_data="games")]])
        await q.edit_message_text("حقیقت یا جرئت؟", reply_markup=kb)
    elif data in ("truth", "dare"):
        pool = ["آخرین باری که خندیدی کی بود؟", "از چه چیزی بیشتر از همه می‌ترسی؟", "خجالت‌آورترین اتفاقی که برات افتاده چی بوده؟"] if data == "truth" else ["یک ایموجی که حالت رو توصیف می‌کنه بفرست.", "تا یک دقیقه فقط با ایموجی جواب بده.", "اسم یک آهنگ موردعلاقه‌ات رو بگو."]
        await q.edit_message_text(("💬 " if data == "truth" else "🔥 ") + random.choice(pool), reply_markup=back_keyboard())
    elif data == "support":
        context.user_data["mode"] = "ticket"
        await q.edit_message_text("🆘 پیام یا مشکل خودت رو در یک پیام بفرست تا برای پشتیبانی ارسالش کنم.", reply_markup=back_keyboard())
    elif data == "notes":
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("➕ یادداشت جدید", callback_data="note_add"),
             InlineKeyboardButton("📚 یادداشت‌های من", callback_data="note_list")],
            [InlineKeyboardButton("⬅️ بازگشت", callback_data="home")]
        ])
        await q.edit_message_text("📝 <b>دفترچه یادداشت</b>", reply_markup=kb, parse_mode=ParseMode.HTML)
    elif data == "note_add":
        context.user_data["mode"] = "note_add"
        await q.edit_message_text("متن یادداشتت رو بفرست:", reply_markup=back_keyboard())
    elif data == "note_list":
        with db() as con:
            notes = con.execute("SELECT note_id,body,created_at FROM notes WHERE user_id=? ORDER BY note_id DESC LIMIT 10", (uid,)).fetchall()
        if not notes:
            text = "هنوز یادداشتی ذخیره نکردی."
        else:
            text = "📚 <b>آخرین یادداشت‌ها:</b>\n\n" + "\n\n".join(
                f"#{n['note_id']} — {escape(n['body'][:300])}" for n in notes)
        await q.edit_message_text(text, reply_markup=back_keyboard(), parse_mode=ParseMode.HTML)
    elif data == "texttools":
        context.user_data["mode"] = "texttools"
        await q.edit_message_text("🔤 متن رو بفرست تا تعداد کلمات و نویسه‌ها، نسخه مرتب‌شده و متن برعکس رو بهت بدم.", reply_markup=back_keyboard())
    elif data == "password":
        password = "".join(secrets.choice(string.ascii_letters + string.digits + "!@#$%^&*_-+") for _ in range(18))
        await q.edit_message_text(f"🔐 <b>رمز پیشنهادی:</b>\n<code>{password}</code>\n\nرمز رو در جای امن نگه دار.", reply_markup=back_keyboard(), parse_mode=ParseMode.HTML)
    elif data == "share":
        context.user_data["mode"] = "share_wait"
        context.user_data["share_items"] = []
        await q.edit_message_text("📦 عکس، فیلم، فایل یا پیام صوتی اول رو بفرست. بعدش می‌پرسم فایل دیگه‌ای هم داری یا نه.", reply_markup=back_keyboard())
    elif data == "share_yes":
        context.user_data["mode"] = "share_wait"
        await q.edit_message_text("فایل بعدی رو بفرست. بعد از هر فایل دوباره می‌پرسم.", reply_markup=back_keyboard())
    elif data == "share_no":
        items = context.user_data.get("share_items", [])
        if not items:
            await q.edit_message_text("هنوز فایلی دریافت نکردم.", reply_markup=back_keyboard())
            return
        token = secrets.token_urlsafe(9).replace("-", "").replace("_", "")[:12]
        with db() as con:
            con.execute("INSERT INTO bundles(token,owner_id,created_at) VALUES(?,?,?)", (token, uid, now()))
            con.executemany("INSERT INTO bundle_items(token,file_type,file_id,caption) VALUES(?,?,?,?)",
                            [(token, x["type"], x["file_id"], x.get("caption")) for x in items])
        link = f"https://t.me/{BOT_USERNAME}?start=f_{token}"
        context.user_data.pop("share_items", None)
        context.user_data.pop("mode", None)
        await q.edit_message_text(f"✅ <b>لینک فایل‌هات آماده شد!</b>\n\n<code>{link}</code>\n\nهرکس ربات رو با این لینک Start کنه، فایل‌ها براش ارسال می‌شن.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ پنل اصلی", callback_data="home")]]), parse_mode=ParseMode.HTML)
    elif data == "admin":
        if not is_admin(uid):
            await q.edit_message_text("⛔ این بخش فقط برای ادمینه.", reply_markup=back_keyboard())
            return
        with db() as con:
            users = con.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
            bundles = con.execute("SELECT COUNT(*) n FROM bundles").fetchone()["n"]
            tickets = con.execute("SELECT COUNT(*) n FROM tickets WHERE status='open'").fetchone()["n"]
        await q.edit_message_text(
            f"⚙️ <b>پنل مدیریت</b>\n\n👥 کاربران: {users}\n📦 لینک‌های ساخته‌شده: {bundles}\n🆘 تیکت‌های باز: {tickets}\n\nبرای پاسخ به تیکت از دستور زیر استفاده کن:\n<code>/reply شناسه_کاربر متن_پاسخ</code>",
            reply_markup=back_keyboard(), parse_mode=ParseMode.HTML)
    elif data == "help":
        await q.edit_message_text(
            "ℹ️ <b>راهنما</b>\n\n🎮 بازی‌های سبک\n🆘 ارسال پیام به پشتیبانی\n📝 ذخیره یادداشت شخصی\n🔤 ابزار شمارش و مرتب‌سازی متن\n🔐 ساخت رمز تصادفی\n📦 ساخت لینک اشتراک فایل\n\nفایل‌های اشتراکی با لینک برای هرکس که لینک را داشته باشد قابل دریافت‌اند؛ اطلاعات خصوصی نفرست.",
            reply_markup=back_keyboard(), parse_mode=ParseMode.HTML)

def extract_file(message):
    caption = message.caption or ""
    if message.photo:
        return {"type": "photo", "file_id": message.photo[-1].file_id, "caption": caption}
    for attr, typ in (("video", "video"), ("document", "document"), ("audio", "audio"),
                      ("animation", "animation"), ("voice", "voice")):
        obj = getattr(message, attr, None)
        if obj:
            return {"type": typ, "file_id": obj.file_id, "caption": caption}
    return None

async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    uid = update.effective_user.id
    mode = context.user_data.get("mode")

    if mode == "share_wait":
        item = extract_file(msg)
        if not item:
            await msg.reply_text("لطفاً عکس، ویدیو، فایل، صدا یا پیام صوتی بفرست.")
            return
        context.user_data.setdefault("share_items", []).append(item)
        count = len(context.user_data["share_items"])
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("➕ آره، فایل دیگه هم دارم", callback_data="share_yes"),
                                    InlineKeyboardButton("✅ نه، لینک رو بساز", callback_data="share_no")]])
        await msg.reply_text(f"✅ فایل شماره {count} دریافت شد.\nچیز دیگه‌ای هم می‌خوای بفرستی؟", reply_markup=kb)
        return

    if mode == "note_add":
        body = (msg.text or msg.caption or "").strip()
        if not body:
            await msg.reply_text("لطفاً متن یادداشت رو بفرست.")
            return
        with db() as con:
            con.execute("INSERT INTO notes(user_id,body,created_at) VALUES(?,?,?)", (uid, body[:4000], now()))
        context.user_data.pop("mode", None)
        await msg.reply_text("✅ یادداشتت ذخیره شد.", reply_markup=main_keyboard())
        return

    if mode == "texttools":
        body = (msg.text or "").strip()
        if not body:
            await msg.reply_text("برای ابزار متن، لطفاً پیام متنی بفرست.")
            return
        words = len(body.split())
        compact = re.sub(r"[ \t]+", " ", body).strip()
        await msg.reply_text(
            f"🔤 <b>نتیجه ابزار متن</b>\n\n📝 تعداد کلمات: {words}\n🔠 تعداد نویسه‌ها: {len(body)}\n\n<b>متن مرتب‌شده:</b>\n<code>{escape(compact[:2500])}</code>\n\n<b>متن برعکس:</b>\n<code>{escape(body[::-1][:1000])}</code>",
            parse_mode=ParseMode.HTML, reply_markup=main_keyboard())
        context.user_data.pop("mode", None)
        return

    if mode == "guess":
        raw = (msg.text or "").strip()
        if not raw.isdigit() or not 1 <= int(raw) <= 20:
            await msg.reply_text("یه عدد بین ۱ تا ۲۰ بفرست.")
            return
        guess = int(raw)
        answer = context.user_data.get("guess_number")
        if guess == answer:
            context.user_data.pop("mode", None)
            context.user_data.pop("guess_number", None)
            await msg.reply_text("🎉 آفرین! درست حدس زدی.", reply_markup=main_keyboard())
        else:
            await msg.reply_text("🔼 بزرگ‌تر حدس بزن." if guess < answer else "🔽 کوچک‌تر حدس بزن.")
        return

    if mode == "ticket":
        body = (msg.text or msg.caption or "").strip()
        if not body and not extract_file(msg):
            await msg.reply_text("لطفاً متن یا یک فایل برای پشتیبانی بفرست.")
            return
        if extract_file(msg):
            await msg.forward(ADMIN_ID)
            body = body or "[فایل ارسال شد]"
        with db() as con:
            cur = con.execute("INSERT INTO tickets(user_id,body,created_at) VALUES(?,?,?)", (uid, body[:4000], now()))
            ticket_id = cur.lastrowid
        await context.bot.send_message(ADMIN_ID, f"🆘 تیکت #{ticket_id}\nکاربر: <code>{uid}</code>\n\n{escape(body[:3000])}\n\nپاسخ: <code>/reply {uid} متن پاسخ</code>", parse_mode=ParseMode.HTML)
        context.user_data.pop("mode", None)
        await msg.reply_text("✅ پیام به پشتیبانی ارسال شد. بعد از بررسی پاسخ می‌گیری.", reply_markup=main_keyboard())
        return

    if msg.text and msg.text.startswith("/"):
        return
    await msg.reply_text("از منوی زیر یکی از امکانات رو انتخاب کن:", reply_markup=main_keyboard())

async def reply_ticket(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if len(context.args) < 2:
        await update.effective_message.reply_text("فرمت: /reply شناسه_کاربر متن پاسخ")
        return
    try:
        target = int(context.args[0])
    except ValueError:
        await update.effective_message.reply_text("شناسه کاربر معتبر نیست.")
        return
    answer = " ".join(context.args[1:])
    try:
        await context.bot.send_message(target, "📩 <b>پاسخ پشتیبانی:</b>\n\n" + escape(answer), parse_mode=ParseMode.HTML)
        await update.effective_message.reply_text("✅ پاسخ ارسال شد.")
    except Exception:
        await update.effective_message.reply_text("❌ ارسال پاسخ انجام نشد؛ شاید کاربر ربات رو Start نکرده باشه.")

async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.effective_message.reply_text("عملیات لغو شد.", reply_markup=main_keyboard())

async def post_init(app: Application):
    global BOT_USERNAME
    me = await app.bot.get_me()
    BOT_USERNAME = me.username or ""

def main():
    init_db()
    app = Application.builder().token(TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("cancel", cancel))
    app.add_handler(CommandHandler("reply", reply_ticket))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, on_message))
    print("Bot is running...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
