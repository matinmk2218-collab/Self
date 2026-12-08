import logging, os, random, re, sqlite3
from datetime import datetime, timedelta, timezone
from telegram import Update, ChatPermissions, ReplyKeyboardMarkup
from telegram.constants import ChatType
from telegram.ext import Application, CommandHandler, MessageHandler, ContextTypes, filters

TOKEN = os.getenv("BOT_TOKEN", "").strip()
try: ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
except ValueError: ADMIN_ID = 0
if not TOKEN or not ADMIN_ID:
    raise RuntimeError("Set BOT_TOKEN and ADMIN_ID environment variables.")

DB_PATH = os.getenv("DB_PATH", "self.db")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("self")

def connect():
    c = sqlite3.connect(DB_PATH); c.row_factory = sqlite3.Row; return c

def init_db():
    with connect() as c:
        c.execute("CREATE TABLE IF NOT EXISTS chats(chat_id INTEGER PRIMARY KEY,title TEXT,antilink INTEGER DEFAULT 0,welcome INTEGER DEFAULT 1)")
        c.execute("CREATE TABLE IF NOT EXISTS warnings(chat_id INTEGER,user_id INTEGER,count INTEGER DEFAULT 0,PRIMARY KEY(chat_id,user_id))")
        c.execute("CREATE TABLE IF NOT EXISTS users(user_id INTEGER PRIMARY KEY,first_seen TEXT)")

def remember(update):
    u, ch = update.effective_user, update.effective_chat
    with connect() as c:
        if u: c.execute("INSERT OR IGNORE INTO users VALUES(?,?)",(u.id,datetime.now(timezone.utc).isoformat()))
        if ch and ch.type in (ChatType.GROUP,ChatType.SUPERGROUP):
            c.execute("INSERT OR IGNORE INTO chats(chat_id,title) VALUES(?,?)",(ch.id,ch.title or ""))
            c.execute("UPDATE chats SET title=? WHERE chat_id=?",(ch.title or "",ch.id))

def owner(update): return bool(update.effective_user and update.effective_user.id == ADMIN_ID)
async def require_owner(update):
    if not owner(update):
        await update.effective_message.reply_text("⛔ این دستور فقط برای مدیر اصلی ربات است.")
        return False
    return True

def target(update, context):
    m=update.effective_message
    if m.reply_to_message and m.reply_to_message.from_user: return m.reply_to_message.from_user
    if context.args and context.args[0].isdigit(): return int(context.args[0])
    return None

async def start(u,c):
    remember(u)
    kb=[["🆔 آیدی من","🎲 تاس","🪙 شیر یا خط"],["❓ راهنما","🎯 حدس عدد"]]
    await u.effective_message.reply_text("سلام! من سلف هستم 🤖\nربات مدیریت گروه و ابزار سرگرمی.\nبرای راهنما /help را بفرست.",reply_markup=ReplyKeyboardMarkup(kb,resize_keyboard=True))

async def help_cmd(u,c):
    await u.effective_message.reply_text(
        "📚 راهنمای سلف\n\nعمومی:\n/start /help /id\n/dice تاس\n/coin شیر یا خط\n/choose گزینه۱ | گزینه۲\n/guess سپس /answer 5\n\nمدیریت گروه (فقط مدیر اصلی؛ روی پیام کاربر ریپلای کن):\n/warn اخطار\n/warnings مشاهده اخطار\n/resetwarns پاک‌کردن اخطار\n/mute [دقیقه] سکوت\n/unmute رفع سکوت\n/ban مسدودسازی\n/unban شناسه\n/kick اخراج\n/antilink_on و /antilink_off\n/welcome_on و /welcome_off\n/pin سنجاق پیام\n/stats آمار\n/broadcast متن پیام\n\nربات را در گروه ادمین کن و دسترسی‌های حذف پیام، محدودکردن و مسدودکردن اعضا را بده.")

async def id_cmd(u,c):
    await u.effective_message.reply_text(f"🆔 آیدی شما: {u.effective_user.id}\nشناسه گفتگو: {u.effective_chat.id}")

async def dice(u,c): await u.effective_message.reply_dice(emoji="🎲")
async def coin(u,c): await u.effective_message.reply_text(random.choice(["🪙 شیر","🪙 خط"]))
async def choose(u,c):
    opts=[x.strip() for x in " ".join(c.args).split("|") if x.strip()]
    if len(opts)<2: return await u.effective_message.reply_text("مثال: /choose چای | قهوه | آب")
    await u.effective_message.reply_text("🎯 انتخاب من: "+random.choice(opts))
async def guess(u,c):
    c.user_data["guess"]=random.randint(1,10)
    await u.effective_message.reply_text("یک عدد بین ۱ تا ۱۰ انتخاب کردم؛ با /answer عدد حدست را بفرست.")
async def answer(u,c):
    n=c.user_data.pop("guess",None)
    if n is None: return await u.effective_message.reply_text("اول /guess را بزن.")
    if not c.args or not c.args[0].isdigit(): return await u.effective_message.reply_text("مثال: /answer 7")
    await u.effective_message.reply_text("🎉 درست حدس زدی!" if int(c.args[0])==n else f"❌ جواب {n} بود.")

async def warn(u,c):
    if not await require_owner(u): return
    t=target(u,c)
    if not t: return await u.effective_message.reply_text("روی پیام کاربر ریپلای کن یا /warn شناسه را بفرست.")
    tid=t.id if hasattr(t,"id") else t
    with connect() as db:
        db.execute("INSERT INTO warnings VALUES(?,?,1) ON CONFLICT(chat_id,user_id) DO UPDATE SET count=count+1",(u.effective_chat.id,tid))
        n=db.execute("SELECT count FROM warnings WHERE chat_id=? AND user_id=?",(u.effective_chat.id,tid)).fetchone()["count"]
    await u.effective_message.reply_text(f"⚠️ اخطار ثبت شد: {n}/3")
    if n>=3:
        try:
            await c.bot.ban_chat_member(u.effective_chat.id,tid)
            await u.effective_message.reply_text("🚫 به دلیل ۳ اخطار، کاربر مسدود شد.")
        except Exception as e: log.warning("auto ban: %s",e)

async def warnings(u,c):
    t=target(u,c); tid=t.id if hasattr(t,"id") else (t or u.effective_user.id)
    with connect() as db:
        r=db.execute("SELECT count FROM warnings WHERE chat_id=? AND user_id=?",(u.effective_chat.id,tid)).fetchone()
    await u.effective_message.reply_text(f"⚠️ تعداد اخطارها: {r['count'] if r else 0}")

async def resetwarns(u,c):
    if not await require_owner(u): return
    t=target(u,c)
    if not t: return await u.effective_message.reply_text("روی پیام کاربر ریپلای کن یا شناسه بده.")
    tid=t.id if hasattr(t,"id") else t
    with connect() as db: db.execute("DELETE FROM warnings WHERE chat_id=? AND user_id=?",(u.effective_chat.id,tid))
    await u.effective_message.reply_text("✅ اخطارها پاک شد.")

async def mute(u,c):
    if not await require_owner(u): return
    t=target(u,c)
    if not t: return await u.effective_message.reply_text("روی پیام کاربر ریپلای کن؛ برای مدت /mute 15")
    tid=t.id if hasattr(t,"id") else t
    mins=max(1,min(int(c.args[-1]),10080)) if c.args and c.args[-1].isdigit() else 10
    try:
        await c.bot.restrict_chat_member(u.effective_chat.id,tid,ChatPermissions(can_send_messages=False),until_date=datetime.now(timezone.utc)+timedelta(minutes=mins))
        await u.effective_message.reply_text(f"🔇 کاربر برای {mins} دقیقه سکوت شد.")
    except Exception as e:
        log.warning("mute: %s",e); await u.effective_message.reply_text("❌ انجام نشد؛ دسترسی ادمین ربات را بررسی کن.")

async def unmute(u,c):
    if not await require_owner(u): return
    t=target(u,c)
    if not t: return await u.effective_message.reply_text("روی پیام کاربر ریپلای کن یا شناسه بده.")
    tid=t.id if hasattr(t,"id") else t
    try:
        await c.bot.restrict_chat_member(u.effective_chat.id,tid,ChatPermissions(can_send_messages=True,can_send_audios=True,can_send_documents=True,can_send_photos=True,can_send_videos=True,can_send_video_notes=True,can_send_voice_notes=True,can_send_polls=True,can_send_other_messages=True,can_add_web_page_previews=True))
        await u.effective_message.reply_text("🔊 سکوت برداشته شد.")
    except Exception as e:
        log.warning("unmute: %s",e); await u.effective_message.reply_text("❌ انجام نشد؛ دسترسی ربات را بررسی کن.")

async def ban(u,c):
    if not await require_owner(u): return
    t=target(u,c)
    if not t: return await u.effective_message.reply_text("روی پیام کاربر ریپلای کن یا شناسه بده.")
    tid=t.id if hasattr(t,"id") else t
    try: await c.bot.ban_chat_member(u.effective_chat.id,tid); await u.effective_message.reply_text("🚫 کاربر مسدود شد.")
    except Exception as e: log.warning("ban: %s",e); await u.effective_message.reply_text("❌ مسدودسازی انجام نشد؛ دسترسی ربات را بررسی کن.")

async def unban(u,c):
    if not await require_owner(u): return
    if not c.args or not c.args[0].isdigit(): return await u.effective_message.reply_text("مثال: /unban 123456789")
    try: await c.bot.unban_chat_member(u.effective_chat.id,int(c.args[0]),only_if_banned=True); await u.effective_message.reply_text("✅ مسدودیت برداشته شد.")
    except Exception as e: log.warning("unban: %s",e); await u.effective_message.reply_text("❌ رفع مسدودیت انجام نشد.")

async def kick(u,c):
    if not await require_owner(u): return
    t=target(u,c)
    if not t: return await u.effective_message.reply_text("روی پیام کاربر ریپلای کن یا شناسه بده.")
    tid=t.id if hasattr(t,"id") else t
    try:
        await c.bot.ban_chat_member(u.effective_chat.id,tid)
        await c.bot.unban_chat_member(u.effective_chat.id,tid,only_if_banned=True)
        await u.effective_message.reply_text("👢 کاربر اخراج شد.")
    except Exception as e: log.warning("kick: %s",e); await u.effective_message.reply_text("❌ اخراج انجام نشد.")

async def flag(u,c,key,value):
    if not await require_owner(u): return
    ch=u.effective_chat
    if ch.type not in (ChatType.GROUP,ChatType.SUPERGROUP): return await u.effective_message.reply_text("این دستور فقط در گروه کار می‌کند.")
    with connect() as db:
        db.execute("INSERT OR IGNORE INTO chats(chat_id,title) VALUES(?,?)",(ch.id,ch.title or ""))
        db.execute(f"UPDATE chats SET {key}=? WHERE chat_id=?",(value,ch.id))
    await u.effective_message.reply_text(("ضدلینک" if key=="antilink" else "خوشامدگویی")+(" فعال شد." if value else " غیرفعال شد."))
async def antilink_on(u,c): await flag(u,c,"antilink",1)
async def antilink_off(u,c): await flag(u,c,"antilink",0)
async def welcome_on(u,c): await flag(u,c,"welcome",1)
async def welcome_off(u,c): await flag(u,c,"welcome",0)

async def pin(u,c):
    if not await require_owner(u): return
    if not u.effective_message.reply_to_message: return await u.effective_message.reply_text("روی پیام موردنظر ریپلای کن و /pin بزن.")
    try: await u.effective_message.reply_to_message.pin(); await u.effective_message.reply_text("📌 پیام سنجاق شد.")
    except Exception as e: log.warning("pin: %s",e); await u.effective_message.reply_text("❌ سنجاق انجام نشد؛ دسترسی ربات را بررسی کن.")

async def stats(u,c):
    if not await require_owner(u): return
    with connect() as db:
        users=db.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
        chats=db.execute("SELECT COUNT(*) n FROM chats").fetchone()["n"]
    await u.effective_message.reply_text(f"📊 کاربران ثبت‌شده: {users}\n👥 گروه‌ها: {chats}")

async def broadcast(u,c):
    if not await require_owner(u): return
    text=u.effective_message.text.partition(" ")[2].strip()
    if not text: return await u.effective_message.reply_text("مثال: /broadcast سلام دوستان")
    with connect() as db: ids=[r["user_id"] for r in db.execute("SELECT user_id FROM users").fetchall()]
    ok=bad=0
    for uid in ids:
        try: await c.bot.send_message(uid,text); ok+=1
        except Exception: bad+=1
    await u.effective_message.reply_text(f"📣 ارسال تمام شد؛ موفق: {ok}، ناموفق: {bad}")

def setting(chat_id,key):
    with connect() as db: r=db.execute(f"SELECT {key} FROM chats WHERE chat_id=?",(chat_id,)).fetchone()
    return r[key] if r else (1 if key=="welcome" else 0)

async def new_members(u,c):
    remember(u); ch=u.effective_chat
    if not setting(ch.id,"welcome"): return
    for member in u.effective_message.new_chat_members:
        if not member.is_bot: await u.effective_message.reply_text(f"سلام {member.first_name}، به گروه خوش اومدی! 🌷")

async def group_filter(u,c):
    remember(u); msg=u.effective_message; ch=u.effective_chat; user=u.effective_user
    if not msg or not user or ch.type not in (ChatType.GROUP,ChatType.SUPERGROUP) or user.is_bot or user.id==ADMIN_ID: return
    if setting(ch.id,"antilink") and msg.text and re.search(r"(https?://|www\\.|t\\.me/|telegram\\.me/)",msg.text,re.I):
        try: await msg.delete()
        except Exception as e: log.warning("anti-link delete: %s",e)

async def buttons(u,c):
    v=(u.effective_message.text or "").strip()
    if v=="🆔 آیدی من": await id_cmd(u,c)
    elif v=="🎲 تاس": await dice(u,c)
    elif v=="🪙 شیر یا خط": await coin(u,c)
    elif v=="❓ راهنما": await help_cmd(u,c)
    elif v=="🎯 حدس عدد": await guess(u,c)

async def errors(u,c): log.exception("Unhandled error",exc_info=c.error)

def main():
    init_db()
    app=Application.builder().token(TOKEN).build()
    handlers={"start":start,"help":help_cmd,"id":id_cmd,"dice":dice,"coin":coin,"choose":choose,"guess":guess,"answer":answer,
      "warn":warn,"warnings":warnings,"resetwarns":resetwarns,"mute":mute,"unmute":unmute,"ban":ban,"unban":unban,"kick":kick,
      "antilink_on":antilink_on,"antilink_off":antilink_off,"welcome_on":welcome_on,"welcome_off":welcome_off,"pin":pin,"stats":stats,"broadcast":broadcast}
    for name,fn in handlers.items(): app.add_handler(CommandHandler(name,fn))
    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS,new_members))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND,group_filter),group=1)
    app.add_handler(MessageHandler(filters.Regex(r"^(🆔 آیدی من|🎲 تاس|🪙 شیر یا خط|❓ راهنما|🎯 حدس عدد)$"),buttons),group=2)
    app.add_error_handler(errors)
    log.info("Self bot started")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__=="__main__": main()
