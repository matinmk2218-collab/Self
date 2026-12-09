import re
import time
import sys
from datetime import datetime, timedelta, timezone

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, ChatPermissions
from telegram.constants import ChatType


def _main_api():
    return sys.modules.get("main") or sys.modules.get("__main__")


LOCK_TYPES = {
    "link": "لینک", "photo": "عکس", "video": "ویدیو", "document": "فایل",
    "audio": "موسیقی", "voice": "ویس", "video_note": "ویدیو مسیج",
    "sticker": "استیکر", "animation": "گیف", "forward": "فوروارد",
    "poll": "نظرسنجی", "contact": "مخاطب", "location": "موقعیت مکانی",
    "text": "متن", "mention": "منشن", "hashtag": "هشتگ"
}
LOCK_ALIASES = {
    "لینک": "link", "عکس": "photo", "تصویر": "photo", "فیلم": "video", "ویدیو": "video",
    "فایل": "document", "موزیک": "audio", "موسیقی": "audio", "ویس": "voice",
    "صدا": "voice", "ویدیو مسیج": "video_note", "استیکر": "sticker", "گیف": "animation",
    "فوروارد": "forward", "نظرسنجی": "poll", "مخاطب": "contact", "شماره": "contact",
    "لوکیشن": "location", "موقعیت": "location", "متن": "text", "منشن": "mention",
    "هشتگ": "hashtag"
}


def init_schema(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS group_mod_settings(
      chat_id INTEGER PRIMARY KEY, warn_limit INTEGER NOT NULL DEFAULT 3,
      warn_action TEXT NOT NULL DEFAULT 'mute', welcome_text TEXT,
      anti_flood INTEGER NOT NULL DEFAULT 1, max_text_len INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS group_locks(
      chat_id INTEGER NOT NULL, kind TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 0,
      PRIMARY KEY(chat_id,kind)
    );
    CREATE TABLE IF NOT EXISTS group_filters(
      chat_id INTEGER NOT NULL, word TEXT NOT NULL, action TEXT NOT NULL DEFAULT 'delete',
      PRIMARY KEY(chat_id,word)
    );
    CREATE TABLE IF NOT EXISTS group_warns(
      chat_id INTEGER NOT NULL, user_id INTEGER NOT NULL, count INTEGER NOT NULL DEFAULT 0,
      updated_at TEXT NOT NULL, PRIMARY KEY(chat_id,user_id)
    );
    CREATE TABLE IF NOT EXISTS group_special(
      chat_id INTEGER NOT NULL, user_id INTEGER NOT NULL, added_by INTEGER NOT NULL,
      added_at TEXT NOT NULL, PRIMARY KEY(chat_id,user_id)
    );
    """)


async def is_admin(chat_id, user_id, ctx):
    try:
        return await _main_api().gadmin(chat_id, user_id, ctx)
    except Exception:
        try:
            member = await ctx.bot.get_chat_member(chat_id, user_id)
            return member.status in ("creator", "administrator") or user_id in ctx.application.bot_data.get("root_admin_ids", set())
        except Exception:
            return user_id in ctx.application.bot_data.get("root_admin_ids", set())


async def is_special(chat_id, user_id):
    db = _main_api().db
    with db() as con:
        return con.execute("SELECT 1 FROM group_special WHERE chat_id=? AND user_id=?",
                           (chat_id, user_id)).fetchone() is not None


def panel_keyboard(chat_id):
    rows = []
    for key in ("link", "photo", "video", "document", "audio", "voice", "sticker",
                "animation", "forward", "poll", "contact", "location", "mention", "hashtag"):
        rows.append([InlineKeyboardButton("🔘 قفل " + LOCK_TYPES[key],
                    callback_data=f"modtoggle:{key}:{chat_id}")])
    rows.append([InlineKeyboardButton("📊 راهنمای تنظیمات و اخطارها",
                                      callback_data=f"modhelp:{chat_id}")])
    return InlineKeyboardMarkup(rows)


def render_welcome(user, chat, template):
    template = template or "👋 سلام {name}، به {group} خوش اومدی!"
    values = {"name": user.full_name, "first_name": user.first_name or "",
              "username": ("@" + user.username) if user.username else "",
              "id": str(user.id), "group": chat.title or ""}
    for key, value in values.items():
        template = template.replace("{" + key + "}", value)
    return template[:4000]


async def _delete(msg):
    try:
        await msg.delete()
        return True
    except Exception:
        return False


async def _mute(ctx, chat_id, user_id, minutes=10):
    until = datetime.now(timezone.utc) + timedelta(minutes=max(1, min(minutes, 525600)))
    await ctx.bot.restrict_chat_member(
        chat_id, user_id, ChatPermissions(can_send_messages=False), until_date=until
    )


async def _warn(msg, ctx, chat_id, user_id, reason=""):
    db, now = _main_api().db, _main_api().now
    with db() as con:
        con.execute("INSERT OR IGNORE INTO group_mod_settings(chat_id) VALUES(?)", (chat_id,))
        con.execute("""INSERT INTO group_warns(chat_id,user_id,count,updated_at) VALUES(?,?,1,?)
          ON CONFLICT(chat_id,user_id) DO UPDATE SET count=count+1,updated_at=excluded.updated_at""",
          (chat_id, user_id, now()))
        count = con.execute("SELECT count FROM group_warns WHERE chat_id=? AND user_id=?",
                            (chat_id, user_id)).fetchone()["count"]
        settings = con.execute("SELECT warn_limit,warn_action FROM group_mod_settings WHERE chat_id=?",
                                (chat_id,)).fetchone()
    await msg.reply_text(f"⚠️ اخطار {count} از {settings['warn_limit']} " + (f"\nدلیل: {reason}" if reason else ""))
    if count >= settings["warn_limit"]:
        try:
            if settings["warn_action"] == "ban":
                await ctx.bot.ban_chat_member(chat_id, user_id)
                action = "بن"
            elif settings["warn_action"] == "delete":
                with db() as con:
                    con.execute("DELETE FROM group_warns WHERE chat_id=? AND user_id=?", (chat_id,user_id))
                action = "پاک شدن اخطارها"
            else:
                await _mute(ctx, chat_id, user_id, 60)
                action = "سکوت یک‌ساعته"
            await msg.reply_text(f"⛔ حد اخطار تکمیل شد؛ مجازات: {action}")
        except Exception:
            await msg.reply_text("اخطار ثبت شد، اما اجرای مجازات به دسترسی ربات نیاز دارد.")


async def handle_callback(update, ctx):
    q = update.callback_query
    parts = q.data.split(":")
    if len(parts) < 2:
        return
    try:
        chat_id = int(parts[-1])
    except ValueError:
        return
    if not await is_admin(chat_id, q.from_user.id, ctx):
        await q.answer("فقط مدیران گروه اجازه دارند.", show_alert=True)
        return
    if parts[0] == "modtoggle" and len(parts) == 3:
        kind = parts[1]
        if kind not in LOCK_TYPES:
            await q.answer("گزینه نامعتبر است.", show_alert=True)
            return
        db = _main_api().db
        with db() as con:
            con.execute("INSERT OR IGNORE INTO group_locks(chat_id,kind,enabled) VALUES(?,?,0)",
                        (chat_id, kind))
            con.execute("UPDATE group_locks SET enabled=1-enabled WHERE chat_id=? AND kind=?",
                        (chat_id, kind))
            enabled = con.execute("SELECT enabled FROM group_locks WHERE chat_id=? AND kind=?",
                                   (chat_id, kind)).fetchone()["enabled"]
        await q.answer("قفل فعال شد." if enabled else "قفل غیرفعال شد.")
        try:
            await q.edit_message_reply_markup(reply_markup=panel_keyboard(chat_id))
        except Exception:
            pass
    elif parts[0] == "modhelp":
        await q.answer()
        await q.message.reply_text(
            "دستورات مدیریت پیشرفته:\n"
            "• با ریپلای: اخطار / حذف اخطار / ویژه / حذف ویژه\n"
            "• حد اخطار 3\n• مجازات اخطار سکوت یا بن یا حذف\n"
            "• فیلتر افزودن کلمه [حذف|اخطار|سکوت|بن]\n"
            "• فیلتر حذف کلمه\n• فیلتر لیست\n"
            "• تنظیم خوشامد متن پیام (متغیرها: {name} {first_name} {username} {id} {group})\n"
            "• حداکثر متن 500\n• مدیریت"
        )


async def process_group_message(update, ctx):
    msg, chat, user = update.effective_message, update.effective_chat, update.effective_user
    if not msg or not user or user.is_bot or chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return False
    text = (msg.text or msg.caption or "").strip()
    low = text.lower()
    admin = await is_admin(chat.id, user.id, ctx)
    special = await is_special(chat.id, user.id)
    privileged = admin or special
    db, now = _main_api().db, _main_api().now

    # Keep a bounded recent-message index for the safe, best-effort purge command.
    recent = ctx.application.bot_data.setdefault("moderation_recent", {})
    bucket = recent.setdefault(chat.id, [])
    bucket.append(msg.message_id)
    del bucket[:-300]

    # Moderation commands
    if low in ("مدیریت", "مدیریت پیشرفته", "modpanel"):
        if not admin:
            await msg.reply_text("⛔ فقط مدیران گروه.")
        else:
            await msg.reply_text("🛡 پنل قفل‌های پیشرفته (هر دکمه وضعیت همان قفل را تغییر می‌دهد):",
                                 reply_markup=panel_keyboard(chat.id))
        return True

    if low.startswith("قفل ") or low.startswith("بازکردن ") or low.startswith("باز کردن "):
        if not admin:
            return True
        action, name = (low.split(" ", 1) if " " in low else ("",""))
        if action == "باز" and name.startswith("کردن "):
            name = name[5:]
        if name.strip() == "گروه":
            return False
        kind = LOCK_ALIASES.get(name.strip())
        if kind:
            enabled = 0 if action.startswith("باز") else 1
            with db() as con:
                con.execute("INSERT INTO group_locks(chat_id,kind,enabled) VALUES(?,?,?) "
                            "ON CONFLICT(chat_id,kind) DO UPDATE SET enabled=excluded.enabled",
                            (chat.id, kind, enabled))
            await msg.reply_text(("🔒 قفل شد: " if enabled else "🔓 باز شد: ") + LOCK_TYPES[kind])
        return True

    if low == "اخطار" or low.startswith("اخطار "):
        if not admin or not msg.reply_to_message or not msg.reply_to_message.from_user:
            return True
        target = msg.reply_to_message.from_user
        reason = text.split(" ", 1)[1] if " " in text else ""
        if target.is_bot or target.id == user.id:
            await msg.reply_text("این کاربر قابل اخطار نیست.")
        else:
            await _warn(msg, ctx, chat.id, target.id, reason)
        return True

    if low in ("حذف اخطار", "پاک کردن اخطار") and msg.reply_to_message and msg.reply_to_message.from_user:
        if admin:
            with db() as con:
                con.execute("DELETE FROM group_warns WHERE chat_id=? AND user_id=?",
                            (chat.id, msg.reply_to_message.from_user.id))
            await msg.reply_text("✅ اخطارهای کاربر پاک شد.")
        return True

    if low in ("ویژه", "کاربر ویژه", "حذف ویژه", "عزل ویژه") and msg.reply_to_message and msg.reply_to_message.from_user:
        if admin:
            target = msg.reply_to_message.from_user
            with db() as con:
                if low in ("ویژه", "کاربر ویژه"):
                    con.execute("INSERT OR REPLACE INTO group_special VALUES(?,?,?,?)",
                                (chat.id,target.id,user.id,now()))
                    answer = "⭐ کاربر ویژه شد."
                else:
                    con.execute("DELETE FROM group_special WHERE chat_id=? AND user_id=?",
                                (chat.id,target.id))
                    answer = "کاربر ویژه حذف شد."
            await msg.reply_text(answer)
        return True

    if low.startswith("حد اخطار "):
        if not admin:
            return True
        try:
            limit = max(1, min(20, int(low.split()[-1])))
            with db() as con:
                con.execute("INSERT OR IGNORE INTO group_mod_settings(chat_id) VALUES(?)", (chat.id,))
                con.execute("UPDATE group_mod_settings SET warn_limit=? WHERE chat_id=?", (limit,chat.id))
            await msg.reply_text(f"✅ حد اخطار روی {limit} تنظیم شد.")
        except ValueError:
            await msg.reply_text("فرمت: حد اخطار 3")
        return True

    if low.startswith("مجازات اخطار "):
        if not admin:
            return True
        action = low.split()[-1]
        actions = {"سکوت":"mute","بن":"ban","حذف":"delete"}
        if action not in actions:
            await msg.reply_text("مجازات باید یکی از این‌ها باشد: سکوت، بن، حذف")
        else:
            with db() as con:
                con.execute("INSERT OR IGNORE INTO group_mod_settings(chat_id) VALUES(?)", (chat.id,))
                con.execute("UPDATE group_mod_settings SET warn_action=? WHERE chat_id=?",
                            (actions[action],chat.id))
            await msg.reply_text("✅ مجازات اخطار تنظیم شد.")
        return True

    if low.startswith("فیلتر افزودن "):
        if not admin:
            return True
        args = text.split()
        if len(args) < 3:
            await msg.reply_text("فرمت: فیلتر افزودن کلمه [حذف|اخطار|سکوت|بن]")
        else:
            word = args[2].casefold()
            action_text = args[3] if len(args)>3 else "حذف"
            action = {"حذف":"delete","اخطار":"warn","سکوت":"mute","بن":"ban"}.get(action_text)
            if not action:
                await msg.reply_text("واکنش نامعتبر است.")
            else:
                with db() as con:
                    con.execute("INSERT OR REPLACE INTO group_filters VALUES(?,?,?)",
                                (chat.id,word,action))
                await msg.reply_text(f"✅ کلمه «{word}» به فیلتر اضافه شد.")
        return True

    if low.startswith("فیلتر حذف "):
        if admin:
            word = text.split(maxsplit=2)[2].casefold()
            with db() as con:
                con.execute("DELETE FROM group_filters WHERE chat_id=? AND word=?", (chat.id,word))
            await msg.reply_text("کلمه از فیلتر حذف شد.")
        return True

    if low == "فیلتر لیست":
        if admin:
            with db() as con:
                words = con.execute("SELECT word,action FROM group_filters WHERE chat_id=? ORDER BY word",
                                    (chat.id,)).fetchall()
            await msg.reply_text("📋 فیلترها:\n" + ("\n".join(f"• {r['word']} ({r['action']})" for r in words) or "خالی است"))
        return True

    if low.startswith("تنظیم خوشامد "):
        if admin:
            template = text.split(" ",2)[2][:4000]
            with db() as con:
                con.execute("INSERT OR IGNORE INTO group_mod_settings(chat_id) VALUES(?)",(chat.id,))
                con.execute("UPDATE group_mod_settings SET welcome_text=? WHERE chat_id=?",(template,chat.id))
            await msg.reply_text("✅ پیام خوشامد ذخیره شد.")
        return True

    if low.startswith("حداکثر متن "):
        if admin:
            try:
                limit = max(0,min(4000,int(low.split()[-1])))
                with db() as con:
                    con.execute("INSERT OR IGNORE INTO group_mod_settings(chat_id) VALUES(?)",(chat.id,))
                    con.execute("UPDATE group_mod_settings SET max_text_len=? WHERE chat_id=?",(limit,chat.id))
                await msg.reply_text("حداکثر طول متن تنظیم شد؛ صفر یعنی غیرفعال.")
            except ValueError:
                await msg.reply_text("فرمت: حداکثر متن 500")
        return True

    if low.startswith("حذف ") and low.split()[-1].isdigit():
        if admin:
            count = max(1,min(100,int(low.split()[-1])))
            ids = bucket[-(count+1):]
            deleted = 0
            for mid in ids:
                if mid == msg.message_id:
                    continue
                try:
                    await ctx.bot.delete_message(chat_id=chat.id,message_id=mid)
                    deleted += 1
                except Exception:
                    pass
            await msg.reply_text(f"🧹 {deleted} پیام حذف شد (تا سقف پیام‌های ثبت‌شده اخیر).")
        return True

    if low in ("لیست ویژه", "کاربران ویژه"):
        if admin:
            with db() as con:
                rows = con.execute("SELECT user_id FROM group_special WHERE chat_id=? ORDER BY user_id",(chat.id,)).fetchall()
            await msg.reply_text("⭐ کاربران ویژه:\\n" + ("\\n".join(str(r["user_id"]) for r in rows) or "موردی ثبت نشده"))
        return True

    if low in ("لیست اخطارها", "اخطارها"):
        if admin:
            with db() as con:
                rows = con.execute("SELECT user_id,count FROM group_warns WHERE chat_id=? AND count>0 ORDER BY count DESC LIMIT 50",(chat.id,)).fetchall()
            await msg.reply_text("⚠️ اخطارهای کاربران:\\n" + ("\\n".join(f"{r['user_id']}: {r['count']}" for r in rows) or "موردی ثبت نشده"))
        return True

    if low == "پاکسازی اخطارها":
        if admin:
            with db() as con:
                con.execute("DELETE FROM group_warns WHERE chat_id=?",(chat.id,))
            await msg.reply_text("تمام اخطارهای این گروه پاک شد.")
        return True

    if low == "پاکسازی فیلترها":
        if admin:
            with db() as con:
                con.execute("DELETE FROM group_filters WHERE chat_id=?",(chat.id,))
            await msg.reply_text("فهرست کلمات فیلترشده پاک شد.")
        return True

    if low in ("ضدفلود خاموش", "ضد فلود خاموش", "anti flood off", "ضدفلود روشن", "ضد فلود روشن", "anti flood on"):
        if admin:
            enabled = 0 if ("خاموش" in low or low.endswith("off")) else 1
            with db() as con:
                con.execute("INSERT OR IGNORE INTO group_mod_settings(chat_id) VALUES(?)",(chat.id,))
                con.execute("UPDATE group_mod_settings SET anti_flood=? WHERE chat_id=?",(enabled,chat.id))
            await msg.reply_text("ضدفلود " + ("فعال شد." if enabled else "غیرفعال شد."))
        return True

    if low == "آمار گروه":
        with db() as con:
            members = con.execute("SELECT COUNT(*) n FROM group_members WHERE chat_id=?",(chat.id,)).fetchone()["n"]
            warnings = con.execute("SELECT COALESCE(SUM(count),0) n FROM group_warns WHERE chat_id=?",(chat.id,)).fetchone()["n"]
            filters_count = con.execute("SELECT COUNT(*) n FROM group_filters WHERE chat_id=?",(chat.id,)).fetchone()["n"]
            specials = con.execute("SELECT COUNT(*) n FROM group_special WHERE chat_id=?",(chat.id,)).fetchone()["n"]
        await msg.reply_text(f"📊 آمار گروه\nاعضای ثبت‌شده: {members}\nاخطارهای فعال: {warnings}\nفیلترها: {filters_count}\nکاربران ویژه: {specials}")
        return True

    # Enforcement for non-privileged users
    if not privileged:
        with db() as con:
            locks = {r["kind"] for r in con.execute(
                "SELECT kind FROM group_locks WHERE chat_id=? AND enabled=1",(chat.id,)).fetchall()}
            settings = con.execute("SELECT anti_flood,max_text_len FROM group_mod_settings WHERE chat_id=?",
                                   (chat.id,)).fetchone()
            filters_rows = con.execute("SELECT word,action FROM group_filters WHERE chat_id=?",
                                        (chat.id,)).fetchall()
        media_kind = None
        if msg.photo: media_kind = "photo"
        elif msg.video: media_kind = "video"
        elif msg.document: media_kind = "document"
        elif msg.audio: media_kind = "audio"
        elif msg.voice: media_kind = "voice"
        elif msg.video_note: media_kind = "video_note"
        elif msg.sticker: media_kind = "sticker"
        elif msg.animation: media_kind = "animation"
        elif msg.poll: media_kind = "poll"
        elif msg.contact: media_kind = "contact"
        elif msg.location or msg.venue: media_kind = "location"
        elif msg.forward_origin: media_kind = "forward"
        if media_kind in locks or ("text" in locks and bool(text)):
            await _delete(msg)
            return True
        if "link" in locks and re.search(r"(https?://|t\.me/|www\.)",text,re.I):
            await _delete(msg); return True
        if "mention" in locks and re.search(r"@[A-Za-z0-9_]{4,}",text):
            await _delete(msg); return True
        if "hashtag" in locks and "#" in text:
            await _delete(msg); return True
        if settings and settings["max_text_len"] and len(text)>settings["max_text_len"]:
            await _delete(msg); return True

        # Anti-flood and duplicate-message detection.
        if settings is None or settings["anti_flood"]:
            clock = time.monotonic()
            flood = ctx.application.bot_data.setdefault("moderation_flood", {})
            key = (chat.id,user.id)
            times = [t for t in flood.get(key,[]) if clock-t < 10]
            times.append(clock); flood[key] = times
            if len(times)>7:
                await _delete(msg)
                try: await _mute(ctx,chat.id,user.id,1)
                except Exception: pass
                return True
            duplicates = ctx.application.bot_data.setdefault("moderation_duplicates", {})
            norm = re.sub(r"\s+"," ",text).casefold()
            if norm and len(norm)>5:
                old = duplicates.get(key)
                if old and old[0]==norm and clock-old[1]<15:
                    await _delete(msg); return True
                duplicates[key]=(norm,clock)

        for row in filters_rows:
            if row["word"].casefold() in text.casefold():
                if row["action"] == "warn":
                    await _warn(msg,ctx,chat.id,user.id,"کلمه ممنوعه")
                await _delete(msg)
                if row["action"] == "mute":
                    try: await _mute(ctx,chat.id,user.id,10)
                    except Exception: pass
                elif row["action"] == "ban":
                    try: await ctx.bot.ban_chat_member(chat.id,user.id)
                    except Exception: pass
                return True
    return False


async def welcome_message(chat_id, user, chat, ctx):
    db = _main_api().db
    with db() as con:
        row = con.execute("SELECT welcome_text FROM group_mod_settings WHERE chat_id=?",
                          (chat_id,)).fetchone()
    await ctx.bot.send_message(chat_id, render_welcome(user,chat,row["welcome_text"] if row else None))
