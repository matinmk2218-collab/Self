# Self — Telegram Userbot

A lightweight Telegram user-account automation bot built with Python + Telethon, designed to run as an always-on worker on Railway.

## Features

- Runs as your Telegram account (not a BotFather bot).
- Handles commands sent by your own account only.
- .help, .ping, .id, .me, and .echo <text>.
- Uses Railway environment variables for credentials and session data.
- No web server or public domain is required.

## 1. Get Telegram API credentials

Create an application at https://my.telegram.org and copy its API_ID and API_HASH.

## 2. Generate your session string locally

On your own computer, install Python 3.10+ and run:

    pip install -r requirements.txt
    python generate_session.py

Sign in with your Telegram phone number and the login code (and 2-step verification password if enabled). Copy the resulting SESSION_STRING.

**Security:** A session string grants access to your Telegram account. Never paste it into chat, commit it to GitHub, or share it. If exposed, terminate that session in Telegram Settings → Devices.

## 3. Deploy on Railway

1. Open https://railway.com/ and create a new project.
2. Choose **Deploy from GitHub repo** and select matinmk2218-collab/Self.
3. Add these variables to the service: API_ID, API_HASH, SESSION_STRING, and optionally LOG_LEVEL=INFO.
4. Set the service start command to `python main.py` (or use the included Procfile worker process).
5. Deploy and check the deployment logs for: Userbot is ready.

This is a persistent worker; it does not need a public domain. Railway reads variables from the service's Variables tab and injects them at runtime.

## Commands

Send these messages from your own Telegram account:

| Command | Action |
|---|---|
| .help | Show available commands |
| .ping | Check that the userbot is online |
| .id | Show current chat and your user ID |
| .me | Show your account information |
| .echo text | Repeat text in the current chat |

## Local run

Create a local .env file based on .env.example, fill in your credentials, then run pip install -r requirements.txt and python main.py.

## Safety notes

- The handler listens only to outgoing messages from the authenticated account.
- Keep your session string private and rotate/revoke it immediately if it leaks.
- Use this project for personal automation and follow Telegram's Terms of Service. Avoid spam, unsolicited bulk messaging, or actions that violate other users' privacy.
