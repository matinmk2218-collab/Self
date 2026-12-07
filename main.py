import logging
import os

from dotenv import load_dotenv
from openai import AsyncOpenAI
from telegram import BotCommand, Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

load_dotenv()

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
)
logger = logging.getLogger(__name__)

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip()
MAX_HISTORY_MESSAGES = int(os.getenv("MAX_HISTORY_MESSAGES", "20"))

allowed_ids_raw = os.getenv("ALLOWED_USER_IDS", "").strip()
ALLOWED_USER_IDS = {
    int(item.strip())
    for item in allowed_ids_raw.split(",")
    if item.strip().isdigit()
}

if not TELEGRAM_BOT_TOKEN:
    raise RuntimeError("متغیر TELEGRAM_BOT_TOKEN تنظیم نشده است.")
if not OPENAI_API_KEY:
    raise RuntimeError("متغیر OPENAI_API_KEY تنظیم نشده است.")

ai = AsyncOpenAI(api_key=OPENAI_API_KEY)

SYSTEM_PROMPT = (
    "تو یک دستیار هوش مصنوعی مفید، دقیق و خوش‌برخورد هستی. "
    "به‌طور پیش‌فرض به زبان فارسی پاسخ بده، مگر اینکه کاربر زبان دیگری بخواهد. "
    "اگر پاسخ را نمی‌دانی، صادقانه بگو و اطلاعات ساختگی ارائه نکن. "
    "پاسخ‌ها را روشن، کاربردی و متناسب با سؤال کاربر بنویس."
)


def is_allowed(update: Update) -> bool:
    if not ALLOWED_USER_IDS:
        return True
    user = update.effective_user
    return bool(user and user.id in ALLOWED_USER_IDS)


async def deny_access(update: Update) -> None:
    if update.effective_message:
        await update.effective_message.reply_text(
            "⛔ دسترسی به این ربات برای حساب شما فعال نیست."
        )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update):
        await deny_access(update)
        return
    await update.effective_message.reply_text(
        "سلام! 👋 من دستیار هوش مصنوعی تو هستم.\n\n"
        "سؤالت رو همین‌جا بفرست تا جواب بدم.\n\n"
        "دستورها:\n"
        "/new - شروع گفتگوی تازه\n"
        "/help - نمایش راهنما"
    )


async def help_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    if not is_allowed(update):
        await deny_access(update)
        return
    await update.effective_message.reply_text(
        "راهنمای ربات 🤖\n\n"
        "• هر پیام متنی بفرستی، هوش مصنوعی به آن پاسخ می‌دهد.\n"
        "• برای پاک کردن سابقه گفتگوی فعلی، /new را بفرست.\n"
        "• گفتگو به‌صورت جداگانه برای هر چت نگهداری می‌شود.\n\n"
        "نکته: سابقه گفتگو در حافظه موقت برنامه است و با راه‌اندازی مجدد "
        "سرویس پاک می‌شود."
    )


async def new_chat(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    if not is_allowed(update):
        await deny_access(update)
        return
    context.chat_data["history"] = []
    await update.effective_message.reply_text(
        "گفتگوی تازه شروع شد. هر سؤالی داری بپرس! ✨"
    )


async def handle_message(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    if not is_allowed(update):
        await deny_access(update)
        return

    message = update.effective_message
    user_text = (message.text or "").strip()
    if not user_text:
        return

    history = context.chat_data.setdefault("history", [])
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages.extend(history)
    messages.append({"role": "user", "content": user_text})

    try:
        await context.bot.send_chat_action(
            chat_id=update.effective_chat.id,
            action=ChatAction.TYPING,
        )
        response = await ai.chat.completions.create(
            model=OPENAI_MODEL,
            messages=messages,
            temperature=0.7,
        )
        answer = response.choices[0].message.content
        if not answer:
            answer = "متأسفم، این بار پاسخی دریافت نکردم. دوباره تلاش کن."

        history.extend(
            [
                {"role": "user", "content": user_text},
                {"role": "assistant", "content": answer},
            ]
        )
        context.chat_data["history"] = history[-MAX_HISTORY_MESSAGES:]

        # تلگرام برای هر پیام متنی محدودیت طول دارد.
        for start_index in range(0, len(answer), 4000):
            await message.reply_text(answer[start_index : start_index + 4000])

    except Exception:
        logger.exception("خطا هنگام دریافت پاسخ از سرویس هوش مصنوعی")
        await message.reply_text(
            "متأسفم، هنگام دریافت پاسخ مشکلی پیش آمد. "
            "کمی بعد دوباره امتحان کن."
        )


async def post_init(application: Application) -> None:
    await application.bot.set_my_commands(
        [
            BotCommand("start", "شروع ربات"),
            BotCommand("help", "راهنمای استفاده"),
            BotCommand("new", "شروع گفتگوی تازه"),
        ]
    )


def main() -> None:
    application = (
        Application.builder()
        .token(TELEGRAM_BOT_TOKEN)
        .post_init(post_init)
        .build()
    )

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("new", new_chat))
    application.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message)
    )

    logger.info("ربات هوش مصنوعی آماده اجراست.")
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
