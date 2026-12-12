import os
import io
from PIL import Image, ImageDraw, ImageFont
import hashlib
import hmac
import time
from urllib.parse import parse_qsl
from pathlib import Path
import tornado.web
import tornado.httpserver
import re
import secrets
import json
import psycopg
from telegram import InputMediaPhoto, InlineKeyboardMarkup, InlineKeyboardButton, Update, ReplyKeyboardMarkup, BotCommand, ForceReply
from telegram.ext import Application, CommandHandler, MessageHandler, ContextTypes, CallbackQueryHandler, TypeHandler, PreCheckoutQueryHandler, filters

from diary_dashboard import diary_card, TABS
import group_sessions
import session_setup
import photo_diary
import message_cleanup
import command_menu
import tips
import logging
from telegram.error import BadRequest

def db():
    return psycopg.connect(os.environ["DATABASE_URL"])

def init():
    with db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS logs (
            chat_id BIGINT NOT NULL, message_id BIGINT NOT NULL,
            user_id BIGINT NOT NULL, name TEXT NOT NULL,
            quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 100),
            created_at TIMESTAMPTZ DEFAULT now(),
            PRIMARY KEY(chat_id,message_id))""")

def init_group():
    with db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS group_dashboard (
            chat_id BIGINT PRIMARY KEY, pinned_id BIGINT, scale INTEGER NOT NULL DEFAULT 1000)""")

async def is_admin(update, context):
    if update.effective_chat.type not in ("group","supergroup"):
        return False
    member = await context.bot.get_chat_member(update.effective_chat.id, update.effective_user.id)
    return member.status in ("administrator","creator")

def group_card(total, people, entries, scale):
    im = Image.new("RGB",(900,620),"#101416")
    d = ImageDraw.Draw(im)
    def font(size):
        return ImageFont.load_default(size=size)
    amber="#efa83d"
    d.rounded_rectangle((24,24,876,596),radius=32,fill="#191f22",outline="#59452d",width=2)
    d.rounded_rectangle((58,56,116,118),radius=9,fill=amber)
    d.arc((104,68,143,107),270,90,fill=amber,width=8)
    d.rounded_rectangle((53,49,121,72),radius=10,fill="#fff0cf")
    for x in (72,84,96,108):
        d.line((x,80,x,106),fill="#332619",width=3)
    d.text((155,53),"COUNTBEER",font=font(42),fill=amber)
    d.text((157,103),"S O C I A L   /   GROUP DIARY",font=font(20),fill="#c9bba4")
    d.line((58,151,842,151),fill="#59452d",width=2)
    d.text((60,179),"MONTHLY RECORDED BEERS  /  UTC",font=font(24),fill="#c9bba4")
    d.text((60,222),str(total),font=font(92),fill=amber)
    d.rounded_rectangle((60,348,840,369),radius=10,fill="#34383b")
    width=int(780*min(1,total/scale))
    if width:
        d.rounded_rectangle((60,348,60+width,369),radius=min(10,width//2),fill=amber)
    d.text((60,388),f"Chart scale: {scale:,}  |  Reporting only",font=font(22),fill="#c9bba4")
    for x,label,value in [(60,"PARTICIPANTS",people),(465,"ENTRIES THIS WEEK",entries)]:
        d.rounded_rectangle((x,445,x+375,554),radius=16,fill="#252b2e")
        d.text((x+18,460),label,font=font(20),fill="#c9bba4")
        d.text((x+18,490),str(value),font=font(36),fill="#fff0cf")
    out=io.BytesIO()
    im.save(out,format="PNG")
    out.seek(0)
    out.name="countbeer.png"
    return out

async def refresh_dashboard(chat_id, bot, create=False):
    with db() as conn:
        cfg = conn.execute("SELECT pinned_id,scale FROM group_dashboard WHERE chat_id=%s",(chat_id,)).fetchone()
        if not cfg:
            return
        row = conn.execute("""SELECT COALESCE(SUM(quantity),0),COUNT(DISTINCT user_id)
            FROM logs WHERE chat_id=%s AND created_at >= date_trunc('month',now())""",(chat_id,)).fetchone()
        entries = conn.execute("SELECT COUNT(*) FROM logs WHERE chat_id=%s AND created_at >= now()-interval '7 days'",(chat_id,)).fetchone()[0]
    total, people = row
    pinned, scale = cfg
    body = f"Monthly group diary: {total} recorded beers, {people} participants. Chart scale {scale}. Automatically updated."
    keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("Open personal diary",url="https://t.me/Countbeerbot?start=dashboard")], [InlineKeyboardButton("New session · admin", callback_data="setup:new")], [InlineKeyboardButton("Download images", callback_data="images:all")]])
    from telegram.error import BadRequest
    if pinned:
        try:
            await bot.edit_message_media(chat_id=chat_id,message_id=pinned,media=InputMediaPhoto(group_card(total,people,entries,scale),caption=body),reply_markup=keyboard)
            if create:
                await bot.pin_chat_message(chat_id,pinned,disable_notification=True)
            return
        except BadRequest as e:
            if "message is not modified" in str(e).lower():
                return
            if not create:
                return
    if create:
        msg = await bot.send_photo(chat_id,group_card(total,people,entries,scale),caption=body,reply_markup=keyboard)
        await bot.pin_chat_message(chat_id,msg.message_id,disable_notification=True)
        with db() as conn:
            conn.execute("UPDATE group_dashboard SET pinned_id=%s WHERE chat_id=%s",(msg.message_id,chat_id))
        if pinned:
            try:
                await bot.unpin_chat_message(chat_id,pinned)
            except BadRequest:
                pass

async def setup_callback(update, context):
    if update.callback_query.data.startswith('setup:pin:'):
        return await session_setup.retry_pin(update, context, db, is_admin)
    await session_setup.callback(update, context, db, is_admin)


async def session_command(update, context):
    if not context.args:
        return await session_setup.begin(update, context, db, is_admin)
    try:
        await group_sessions.command(update, context, db, is_admin)
    except BadRequest:
        await update.effective_message.reply_text('Unable to pin the session. Give me permission to pin messages, then retry /session.')


async def session_callback(update, context):
    await group_sessions.callback(update, context, db, is_admin)


async def safe_refresh(chat_id,bot, session_ids=()):
    for sid in {None, *session_ids}:
        try:
            await group_sessions.refresh(chat_id, bot, db, sid)
        except Exception:
            logging.exception('Unable to refresh session dashboard for chat %s', chat_id)
    try:
        await refresh_dashboard(chat_id,bot)
    except Exception:
        pass

async def dashboard(update,context):
    if not await is_admin(update,context):
        await update.effective_message.reply_text("Group administrators only.")
        return
    cid=update.effective_chat.id
    with db() as conn:
        conn.execute("INSERT INTO group_dashboard(chat_id) VALUES (%s) ON CONFLICT DO NOTHING",(cid,))
    try:
        await refresh_dashboard(cid,context.bot,create=True)
    except Exception:
        await update.effective_message.reply_text("Unable to pin dashboard. Check my group administrator permissions.")

async def setscale(update,context):
    if not await is_admin(update,context):
        await update.effective_message.reply_text("Group administrators only.")
        return
    if len(context.args)!=1 or not re.fullmatch(r"[0-9]{1,7}",context.args[0]) or int(context.args[0])<1:
        await update.effective_message.reply_text("Usage: /setscale 1000")
        return
    cid=update.effective_chat.id
    with db() as conn:
        conn.execute("""INSERT INTO group_dashboard(chat_id,scale) VALUES (%s,%s)
            ON CONFLICT(chat_id) DO UPDATE SET scale=EXCLUDED.scale""",(cid,int(context.args[0])))
    await update.effective_message.reply_text("Chart scale saved. Use /dashboard to pin.")
    await safe_refresh(cid,context.bot)

def menu():
    rows = [["📊 My stats", "📝 How to log"], ["↩️ Undo last", "📷 Photo help"], ["Download images", tips.LABEL]]
    return ReplyKeyboardMarkup(rows, resize_keyboard=True, is_persistent=True)

def diary_data(chat_id, user_id):
    with db() as conn:
        conn.execute("SET LOCAL TIME ZONE 'UTC'")
        totals = conn.execute("""SELECT
            COALESCE(SUM(quantity) FILTER (WHERE created_at >= now()-interval '24 hours'),0),
            COALESCE(SUM(quantity),0) FROM logs WHERE chat_id=%s AND user_id=%s""",
            (chat_id, user_id)).fetchone()
        days = conn.execute("""SELECT d::date, COALESCE(SUM(l.quantity),0)
            FROM generate_series(current_date-6,current_date,interval '1 day') d
            LEFT JOIN logs l ON l.chat_id=%s AND l.user_id=%s AND l.created_at::date=d::date
            GROUP BY d ORDER BY d""", (chat_id, user_id)).fetchall()
    return {"today": totals[0], "total": totals[1], "days": days}


def diary_buttons(user_id, tab):
    def button(label, action):
        return InlineKeyboardButton(label, callback_data=f"diary:{user_id}:{action}")
    return InlineKeyboardMarkup([
        [button(("• " if tab == name else "") + name.title(), name) for name in TABS],
        [button("📝 Log beer", "log"), button("↩️ Undo", "undo"), button("↻ Refresh", tab)],
        [InlineKeyboardButton("Download images", callback_data="images:all"), InlineKeyboardButton(tips.LABEL, callback_data="tip:menu")],
    ])


async def show_diary(update, tab="overview", notice=None):
    uid, cid = update.effective_user.id, update.effective_chat.id
    data = diary_data(cid, uid)
    caption = (f"COUNTBEER · {tab.title()} · Records in this chat\n"
               f"Last 24 hours: {data['today']} · All time: {data['total']}\n"
               "Send '1 beer' or /beer 1 to log. Daily history uses UTC.")
    if notice:
        caption += "\n" + notice
    card = diary_card(data, tab)
    keyboard = diary_buttons(uid, tab)
    if update.callback_query:
        try:
            await update.callback_query.edit_message_media(
                media=InputMediaPhoto(card, caption=caption), reply_markup=keyboard)
        except BadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                raise
    else:
        await update.effective_message.reply_photo(card, caption=caption, reply_markup=keyboard)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await command_menu.refresh_for_chat(update, context)
    if context.args and context.args[0] == 'tip':
        return await tip_command(update, context)
    # Replace any previously installed reply keyboard containing the miniapp button.
    if update.effective_chat.type == "private":
        await update.effective_message.reply_text("Your diary is right here in chat.", reply_markup=menu())
    await show_diary(update)
    if update.effective_chat.type in ('group', 'supergroup'):
        await update.effective_message.reply_text('Group sessions', reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton('New session · admin', callback_data='setup:new')]]))


async def help_command(update, context):
    await update.effective_message.reply_text(
        "Use /start to open your dashboard. Log with '1 beer' or /beer 1. "
        "Use /stats to review totals and /undo to remove your latest entry. "
        "Group admins: /session shared 20, /session race 10, or /session battle 30. "
        "Support the bot: /tip. Payment help and refunds: /paysupport. "
        + photo_diary.HELP)


async def diary_callback(update, context):
    query = update.callback_query
    _, owner, action = query.data.split(":", 2)
    if owner != str(update.effective_user.id):
        await query.answer("This diary belongs to someone else. Use /start for yours.", show_alert=True)
        return
    await query.answer()
    if action in TABS:
        await show_diary(update, action)
    elif action == "log":
        await query.message.reply_text(
            "Reply with a quantity and 'beer', for example '1 beer', or use /beer 1.",
            reply_markup=ForceReply(selective=True, input_field_placeholder="1 beer"))
    elif action == "undo":
        with db() as conn:
            row = conn.execute("""SELECT message_id, quantity FROM logs
                WHERE chat_id=%s AND user_id=%s ORDER BY created_at DESC,message_id DESC LIMIT 1""",
                (update.effective_chat.id, update.effective_user.id)).fetchone()
        if not row:
            await show_diary(update, notice="No entries to remove.")
            return
        await query.edit_message_caption(
            caption=f"Remove your latest entry of {row[1]} beer(s)?",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("Remove entry", callback_data=f"diary:{owner}:delete:{row[0]}"),
                InlineKeyboardButton("Cancel", callback_data=f"diary:{owner}:overview")]]))
    elif action.startswith("delete:"):
        # Delete the confirmed entry only: a repeated click cannot remove the next one.
        message_id = int(action.split(":", 1)[1])
        with db() as conn:
            affected = group_sessions.affected_sessions(conn, update.effective_chat.id, update.effective_user.id, message_id)
            result = conn.execute("DELETE FROM logs WHERE chat_id=%s AND user_id=%s AND message_id=%s",
                                  (update.effective_chat.id, update.effective_user.id, message_id))
            removed = result.rowcount
        await show_diary(update, notice="Entry removed." if removed else "Entry already removed.")
        if removed:
            await safe_refresh(update.effective_chat.id, context.bot, affected)


async def post_init(app):
    message_cleanup.start(app, db)
    await command_menu.register(app.bot)


async def record(update, quantity):
    if not 1 <= quantity <= 100:
        await update.effective_message.reply_text("Enter a valid quantity from 1 to 100.")
        return
    user = update.effective_user
    msg = update.effective_message
    if not user or not msg:
        return
    with db() as conn:
        added = photo_diary.save_counts(conn, msg.chat_id, msg.message_id, user.id,
                                       [(user.id, user.full_name, quantity)])
    await msg.reply_text(f"✓ <b>Entry saved</b>\nRecorded: {quantity} beer(s).\nUse /undo to correct this entry." if added else "ℹ️ This entry is already saved.", parse_mode="HTML")
    if added:
        await safe_refresh(msg.chat_id, msg.get_bot())

async def roll(update, context):
    if len(context.args) != 1 or not re.fullmatch(r"[0-9]{1,9}", context.args[0]):
        await update.effective_message.reply_text("Usage: /roll 100 — choose a maximum from 0 to 999999999.")
        return
    maximum = int(context.args[0])
    result = secrets.randbelow(maximum + 1)
    await update.effective_message.reply_text(f"🎲 {update.effective_user.full_name} rolled {result} (0–{maximum}).")


async def beer(update, context):
    if len(context.args) != 1 or not re.fullmatch(r"[0-9]{1,3}", context.args[0]):
        await update.effective_message.reply_text("Usage: /beer 1")
        return
    await record(update, int(context.args[0]))

WORDS = {"a":1,"one":1,"two":2,"three":3,"four":4,"five":5,"six":6,"seven":7,"eight":8,"nine":9,"ten":10}

async def tip_command(update, context):
    await tips.menu(update, context, db)

async def tip_callback(update, context):
    await tips.callback(update, context, db)

async def tip_checkout(update, context):
    await tips.checkout(update, context, db)

async def tip_paid(update, context):
    await tips.paid(update, context, db)

async def paysupport(update, context):
    await tips.support(update, context, db)

async def natural(update, context):
    if update.effective_message.text == tips.LABEL:
        return await tip_command(update, context)
    if await tips.reply(update, context, db):
        return
    if await session_setup.reply(update, context, db, is_admin):
        return
    if await photo_diary.text(update, context, db, safe_refresh):
        return
    msg = update.effective_message
    if msg.text == "Download images":
        return await exportphotos(update, context)
    if msg.text == "📊 My stats":
        return await stats(update, context)
    if msg.text == "↩️ Undo last":
        return await undo(update, context)
    if msg.text == "📝 How to log":
        return await help_command(update, context)
    if msg.text == "📷 Photo help":
        return await msg.reply_text(photo_diary.HELP)
    match = re.fullmatch(r"\s*(?:(?:i\s+)?(?:had|drank|finished)\s+)?([0-9]{1,3}|a|one|two|three|four|five|six|seven|eight|nine|ten)\s+(?:(?:angkor|anchor|cambodia|singha|chang|leo|heineken)\s+)?beers?[.!]?\s*", msg.text, re.I)
    if match:
        raw = match.group(1).lower()
        quantity = int(raw) if raw.isdigit() else WORDS[raw]
        await record(update, quantity)

async def photo(update, context):
    await photo_diary.receive(update, context, db, safe_refresh)


async def photo_callback(update, context):
    await photo_diary.callback(update, context, db, safe_refresh)


async def remember_person(update, context):
    await photo_diary.observe(update, context, db)


async def exportphotos(update, context):
    session = None
    if update.callback_query and update.callback_query.data != 'images:all':
        session = int(update.callback_query.data.split(':')[1])
    elif context.args:
        if len(context.args) != 1 or not context.args[0].isdigit():
            await update.effective_message.reply_text('Use /exportphotos for all saved images in this chat, or the session’s Download images button.')
            return
        session = int(context.args[0])
    # Keep ordinary logging responsive while a potentially large export runs.
    context.application.create_task(photo_diary.export(update, context, db, session), update=update)


async def groupstats(update, context):
    with db() as conn:
        row = conn.execute("SELECT COUNT(DISTINCT user_id), COUNT(*) FROM logs WHERE chat_id=%s", (update.effective_chat.id,)).fetchone()
    await update.effective_message.reply_text(f"Group diary: {row[0]} contributors, {row[1]} recorded entries.")

async def adminremove(update, context):
    msg = update.effective_message
    member = await context.bot.get_chat_member(update.effective_chat.id, update.effective_user.id)
    if member.status not in ("administrator", "creator"):
        await msg.reply_text("Group administrators only.")
        return
    if not msg.reply_to_message:
        await msg.reply_text("Reply to an incorrect original log message with /remove.")
        return
    with db() as conn:
        source = photo_diary.source_message(conn, msg.chat_id, msg.reply_to_message.message_id)
        affected = group_sessions.affected_sessions(conn, msg.chat_id, message_id=source)
        result = conn.execute("DELETE FROM logs WHERE chat_id=%s AND message_id=%s", (msg.chat_id,source))
        removed = result.rowcount
    await msg.reply_text("Entry removed." if removed else "No matching entry.")
    if removed:
        await safe_refresh(msg.chat_id,context.bot, affected)

async def stats(update, context):
    with db() as conn:
        row = conn.execute("""SELECT
            COALESCE(SUM(quantity) FILTER (WHERE created_at >= now()-interval '24 hours'),0),
            COALESCE(SUM(quantity) FILTER (WHERE created_at >= now()-interval '7 days'),0),
            COALESCE(SUM(quantity),0)
            FROM logs WHERE chat_id=%s AND user_id=%s""",
            (update.effective_chat.id,update.effective_user.id)).fetchone()
    await update.effective_message.reply_text(
        f"📊 <b>YOUR DIARY</b>\n━━━━━━━━━━━━━━\n\nLast 24 hours   <b>{row[0]}</b>\nLast 7 days      <b>{row[1]}</b>\nAll time              <b>{row[2]}</b>\n\n<i>Recorded beers in this chat.</i>", parse_mode="HTML")

async def undo(update, context):
    with db() as conn:
        affected = group_sessions.affected_sessions(conn, update.effective_chat.id, update.effective_user.id)
        result = conn.execute("""DELETE FROM logs WHERE (chat_id,message_id,user_id) IN (
            SELECT chat_id,message_id,user_id FROM logs WHERE chat_id=%s AND user_id=%s
            ORDER BY created_at DESC,message_id DESC LIMIT 1)""",
            (update.effective_chat.id,update.effective_user.id))
        removed = result.rowcount
    await update.effective_message.reply_text("Latest entry removed." if removed else "No entries to remove.")
    if removed:
        await safe_refresh(update.effective_chat.id,context.bot, affected)

def verified_user(raw):
    pairs = dict(parse_qsl(raw, keep_blank_values=True))
    supplied = pairs.pop("hash", "")
    check = "\n".join(k+"="+v for k,v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", os.environ["TELEGRAM_BOT_TOKEN"].encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(hmac.new(secret,check.encode(),hashlib.sha256).hexdigest(), supplied):
        raise ValueError("Invalid signature")
    if abs(time.time()-int(pairs["auth_date"])) > 3600:
        raise ValueError("Expired session")
    return int(json.loads(pairs["user"])["id"])

class Dashboard(tornado.web.RequestHandler):
    def get(self):
        self.set_header("Content-Type","text/html; charset=utf-8")
        self.finish(Path(__file__).with_name("miniapp.html").read_text(encoding="utf-8"))

class DiaryData(tornado.web.RequestHandler):
    def post(self):
        try:
            uid = verified_user(json.loads(self.request.body)["initData"])
        except Exception:
            self.set_status(401)
            self.finish({"error":"Open the dashboard from Telegram again."})
            return
        with db() as conn:
            totals = conn.execute("""SELECT COALESCE(SUM(quantity) FILTER (WHERE created_at >= now()-interval '24 hours'),0),
                COALESCE(SUM(quantity),0) FROM logs WHERE user_id=%s AND chat_id=%s""",(uid,uid)).fetchone()
            daily = conn.execute("""SELECT d::date::text, COALESCE(SUM(l.quantity),0)
                FROM generate_series(current_date-6,current_date,interval '1 day') d
                LEFT JOIN logs l ON l.user_id=%s AND l.chat_id=%s AND l.created_at::date=d::date
                GROUP BY d ORDER BY d""",(uid,uid)).fetchall()
        self.finish({"today":totals[0],"total":totals[1],"days":[{"date":d,"count":n} for d,n in daily]})

async def serve(app):
    import asyncio
    secret = hashlib.sha256(os.environ["WEBHOOK_SECRET"].encode()).hexdigest()
    class Hook(tornado.web.RequestHandler):
        async def post(self):
            if not hmac.compare_digest(self.request.headers.get("X-Telegram-Bot-Api-Secret-Token",""),secret):
                self.set_status(403)
                return
            update = Update.de_json(json.loads(self.request.body),app.bot)
            if update.pre_checkout_query:
                # Telegram requires a checkout answer within 10 seconds; bypass the diary queue.
                await tips.checkout(update, None, db)
                self.finish("ok")
                return
            if update.effective_message and update.effective_message.successful_payment:
                # Persist the financial receipt before acknowledging delivery to Telegram.
                tips.save_payment(update, db)
            await app.update_queue.put(update)
            self.finish("ok")
    class Health(tornado.web.RequestHandler):
        def get(self):
            self.finish("ok")
    async with app:
        await post_init(app)
        server = tornado.web.Application([(r"/",Health),(r"/app",Dashboard),(r"/api/diary",DiaryData),(r"/telegram",Hook)])
        server.listen(int(os.getenv("PORT","10000")),address="0.0.0.0")
        await app.start()
        try:
            await app.bot.set_webhook(os.environ["RENDER_EXTERNAL_URL"]+"/telegram",secret_token=secret,allowed_updates=["message", "callback_query", "pre_checkout_query"])
            await asyncio.Event().wait()
        finally:
            await message_cleanup.stop(app)
            await app.stop()

def main():
    init()
    init_group()
    with db() as conn:
        group_sessions.init(conn)
        session_setup.init(conn)
        photo_diary.init(conn)
        tips.init(conn)
    app = Application.builder().bot(message_cleanup.CleanupBot(token=os.environ["TELEGRAM_BOT_TOKEN"], cleanup_db=db)).post_init(post_init).post_shutdown(message_cleanup.stop).build()
    app.add_handler(TypeHandler(Update, remember_person), group=-1)
    for name, handler in [("tip",tip_command),("paysupport",paysupport),("roll",roll),("exportphotos",exportphotos),("session",session_command),("start",start),("help",help_command),("beer",beer),("stats",stats),("undo",undo),("groupstats",groupstats),("remove",adminremove),("dashboard",dashboard),("setup",dashboard),("refresh",dashboard),("setscale",setscale)]:
        app.add_handler(CommandHandler(name,handler))
    app.add_handler(PreCheckoutQueryHandler(tip_checkout))
    app.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT, tip_paid))
    app.add_handler(CallbackQueryHandler(tip_callback, pattern=r"^tip:(?:menu|custom|amount:[0-9]{1,4}|refund:[a-f0-9]{32})$"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND,natural))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.MimeType("image/jpeg") | filters.Document.MimeType("image/png") | filters.Document.MimeType("image/webp"),photo))
    app.add_handler(CallbackQueryHandler(photo_callback, pattern=r"^photo:[0-9]+:(?:[123]|reply|skip|previous)$"))
    app.add_handler(CallbackQueryHandler(exportphotos, pattern=r"^images:(?:all|[0-9]+)$"))
    app.add_handler(CallbackQueryHandler(setup_callback, pattern=r"^setup:(?:new|pin:[0-9]+|[a-f0-9]{12}:[a-z0-9]+)$"))
    app.add_handler(CallbackQueryHandler(session_callback, pattern=r"^session:[0-9]+:(?:join[01]|start|end|confirm|refresh)$"))
    app.add_handler(CallbackQueryHandler(diary_callback, pattern=r"^diary:[0-9]+:(?:overview|history|trends|settings|log|undo|delete:[0-9]+)$"))
    if os.getenv("RENDER_EXTERNAL_URL"):
        import asyncio
        asyncio.run(serve(app))
    else:
        app.run_polling(allowed_updates=["message", "callback_query", "pre_checkout_query"])

if __name__ == "__main__":
    main()
