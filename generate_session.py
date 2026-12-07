"""Run locally to create SESSION_STRING. Never commit or share the output."""
import asyncio
import getpass
from telethon import TelegramClient
from telethon.sessions import StringSession

async def main():
    api_id = int(input("Telegram API_ID: ").strip())
    api_hash = getpass.getpass("Telegram API_HASH (hidden): ").strip()
    async with TelegramClient(StringSession(), api_id, api_hash) as client:
        print("\nYour SESSION_STRING (keep it secret):\n")
        print(client.session.save())
        print("\nCopy it directly to Railway's SESSION_STRING variable.")
        print("Do not send it to anyone or commit it to GitHub.")

if __name__ == "__main__":
    asyncio.run(main())
