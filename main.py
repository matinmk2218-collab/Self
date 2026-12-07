import logging
import os
import sqlite3
from pathlib import Path

from dotenv import load_dotenv
from telegram import BotCommand, Update
from telegram.constants import ChatType
from telegram.ext import Application, CommandHandler, ContextTypes

load_dotenv()

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
ADMIN_ID_RAW = os.getenv("ADMIN_ID", "").strip()
DB_PATH = Path(os.getenv("DATABASE_PATH", "bot_users.db"))

if not BOT_TOKEN:
    raise RuntimeError("متغیر TELEGRAM_BOT_TOKEN تنظیم نشده است.")
if not ADMIN_ID_RAW.isdigit():
    raise RuntimeError("متغیر ADMIN_ID باید شناسه عددی تلگرام ادمین باشد.")
ADMIN_ID = int(ADMIN_ID_RAW)


def connect_db():
    connection = sqlite3.connect(DB_PATH)
    connection.execute(
        "CREATE TABLE IF NOT EXISTS users (chat_id INTEGER PRIMARY KEY, "
        "first_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
    )
    return connection


def save_user(chat_id: int) -> None:
    with connect_db() as connection:
        connection.execute(
            "INSERT OR IGNORE INTO users (chat_id) VALUES (?)", (chat_id,)
        )


def get_user_ids() -> list[int]:
    with connect_db() as connection:
        rows = connection.execute("SELECT chat_id FROM users").fetchall()
    return [row[0] for row in rows]


def is_admin(update: Update) -> bool:
    user = update.effective_user
    return bool(user and user.id == ADMIN_ID)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    user = update.effective_user
    if not chat or chat.type != ChatType.PRIVATE:
        await update.effective_message.reply_text("لطفاً در گفتگوی خصوصی با ربات شروع کنید.")
        return
    save_user(chat.id)
    await update.effective_message.reply_text(
        f"سلام {user.first_name if user else ''}! 👋\n\n"
        "به ربات اطلاع‌رسانی خوش اومدی. از این به بعد پیام‌های عمومی مدیر رو همین‌جا دریافت می‌کنی.\n"
        "برای راهنما /help رو بزن."
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (
        "🤖 راهنمای ربات\n\n"
        "/start - فعال‌سازی ربات و ثبت شما برای دریافت اطلاعیه‌ها\n"
        "/help - نمایش این راهنما\n"
        "/id - نمایش شناسه عددی تلگرام شما\n\n"
        "این ربات فقط پیام‌های اطلاع‌رسانی مدیر را برای کاربران ثبت‌شده ارسال می‌کند."
    )
    if is_admin(update):
        text += "\n\nدستورهای مدیر:\n/stats - آمار کاربران\n/broadcast متن پیام - ارسال پیام همگانی"
    await update.effective_message.reply_text(text)


async def show_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    await update.effective_message.reply_text(
        f"شناسه عددی تلگرام شما: `{user.id}`", parse_mode="Markdown"
    )


async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update):
        await update.effective_message.reply_text("⛔ این دستور فقط برای مدیر است.")
        return
    await update.effective_message.reply_text(
        f"👥 تعداد کاربران ثبت‌شده: {len(get_user_ids())}"
    )


async def broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update):
        await update.effective_message.reply_text("⛔ این دستور فقط برای مدیر است.")
        return

    message = update.effective_message
    if message.reply_to_message:
        source_message = message.reply_to_message
        send_copy = True
        if context.args:
            await message.reply_text("برای ارسال پیامِ ریپلای‌شده، متن اضافه بعد از دستور ننویس.")
            return
    elif context.args:
        source_message = None
        send_copy = False
        broadcast_text = " ".join(context.args)
    else:
        await message.reply_text(
            "روش استفاده:\n/broadcast متن پیام\n\nیا روی یک پیام ریپلای کن و فقط /broadcast رو بفرست."
        )
        return

    user_ids = get_user_ids()
    sent = 0
    failed = 0
    status = await message.reply_text("⏳ در حال ارسال پیام همگانی...")

    for chat_id in user_ids:
        try:
            if send_copy:
                await context.bot.copy_message(
                    chat_id=chat_id,
                    from_chat_id=source_message.chat_id,
                    message_id=source_message.message_id,
                )
            else:
                await context.bot.send_message(chat_id=chat_id, text=broadcast_text)
            sent += 1
        except Exception as error:
            failed += 1
            logger.warning("ارسال به %s ناموفق بود: %s", chat_id, error)

    await status.edit_text(
        f"✅ ارسال همگانی تمام شد.\n\nموفق: {sent}\nناموفق: {failed}"
    )


async def post_init(application: Application) -> None:
    await application.bot.set_my_commands(
        [
            BotCommand("start", "شروع و عضویت در اطلاعیه‌ها"),
            BotCommand("help", "راهنمای ربات"),
            BotCommand("id", "نمایش شناسه تلگرام"),
        ]
    )


def main() -> None:
    application = Application.builder().token(BOT_TOKEN).post_init(post_init).build()
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("id", show_id))
    application.add_handler(CommandHandler("stats", stats))
    application.add_handler(CommandHandler("broadcast", broadcast))
    logger.info("ربات اطلاع‌رسانی آماده اجراست.")
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
