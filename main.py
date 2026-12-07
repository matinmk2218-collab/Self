import asyncio
import logging
import os
import re
import sys

from dotenv import load_dotenv
from telethon import TelegramClient, events
from telethon.sessions import StringSession

load_dotenv()

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO").upper(), format="%(asctime)s | %(levelname)s | %(name)s | %(message)s", stream=sys.stdout)
log = logging.getLogger("self-userbot")


def required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


async def main() -> None:
    api_id = int(required_env("API_ID"))
    api_hash = required_env("API_HASH")
    session_string = required_env("SESSION_STRING")
    client = TelegramClient(StringSession(session_string), api_id, api_hash, auto_reconnect=True, connection_retries=5, retry_delay=5)
    await client.connect()
    if not await client.is_user_authorized():
        raise RuntimeError("SESSION_STRING is not authorized. Generate a fresh session locally.")
    me = await client.get_me()
    log.info("Connected as @%s (id=%s)", me.username or "no_username", me.id)
    command_pattern = re.compile(r"^\.(help|ping|id|me|echo)(?:\s+([\s\S]*))?$", re.IGNORECASE)

    @client.on(events.NewMessage(outgoing=True, pattern=command_pattern))
    async def command_handler(event):
        command = event.pattern_match.group(1).lower()
        argument = (event.pattern_match.group(2) or "").strip()
        if command == "help":
            await event.reply("**Self Userbot**\n.ping — check online\n.id — show chat and user IDs\n.me — show account info\n.echo <text> — repeat text\n.help — show this message")
        elif command == "ping":
            await event.reply("Pong! 🟢")
        elif command == "id":
            sender = await event.get_sender()
            await event.reply(f"**Chat ID:** {event.chat_id}\n**Your ID:** {sender.id if sender else me.id}")
        elif command == "me":
            username = f"@{me.username}" if me.username else "ندارد"
            name = " ".join(x for x in [me.first_name, me.last_name] if x)
            await event.reply(f"**Name:** {name or 'ندارد'}\n**Username:** {username}\n**User ID:** {me.id}")
        elif command == "echo":
            await event.reply(argument if argument else "استفاده: .echo متن موردنظر", parse_mode=None)

    log.info("Userbot is ready. Send .help from your Telegram account.")
    await client.run_until_disconnected()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info("Stopped by user.")
    except Exception:
        log.exception("Userbot stopped with an error.")
        raise
