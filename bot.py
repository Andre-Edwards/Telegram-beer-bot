import os
import re
import psycopg
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, ContextTypes, filters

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

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "Beer diary: log a beer with /beer 1 or '1 beer'. "
        "Use /stats for your totals and /undo to remove your latest entry. "
        "Only log actual consumption; there is no drinking target.")

async def record(update, quantity):
    if not 1 <= quantity <= 100:
        await update.effective_message.reply_text("Enter a valid quantity from 1 to 100.")
        return
    user = update.effective_user
    msg = update.effective_message
    if not user or not msg:
        return
    with db() as conn:
        result = conn.execute(
            "INSERT INTO logs(chat_id,message_id,user_id,name,quantity) VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (msg.chat_id,msg.message_id,user.id,user.full_name,quantity))
        added = result.rowcount
    await msg.reply_text("Entry recorded." if added else "Already recorded.")

async def beer(update, context):
    if len(context.args) != 1 or not re.fullmatch(r"[0-9]{1,3}", context.args[0]):
        await update.effective_message.reply_text("Usage: /beer 1")
        return
    await record(update, int(context.args[0]))

async def natural(update, context):
    match = re.fullmatch(r"\s*([0-9]{1,3})\s+beers?\s*", update.effective_message.text, re.I)
    if match:
        await record(update, int(match.group(1)))

async def stats(update, context):
    with db() as conn:
        row = conn.execute("""SELECT
            COALESCE(SUM(quantity) FILTER (WHERE created_at >= now()-interval '24 hours'),0),
            COALESCE(SUM(quantity) FILTER (WHERE created_at >= now()-interval '7 days'),0),
            COALESCE(SUM(quantity),0)
            FROM logs WHERE chat_id=%s AND user_id=%s""",
            (update.effective_chat.id,update.effective_user.id)).fetchone()
    await update.effective_message.reply_text(
        f"Your diary\nLast 24 hours: {row[0]}\nLast 7 days: {row[1]}\nLifetime: {row[2]}")

async def undo(update, context):
    with db() as conn:
        result = conn.execute("""DELETE FROM logs WHERE (chat_id,message_id) IN (
            SELECT chat_id,message_id FROM logs WHERE chat_id=%s AND user_id=%s
            ORDER BY created_at DESC,message_id DESC LIMIT 1)""",
            (update.effective_chat.id,update.effective_user.id))
        removed = result.rowcount
    await update.effective_message.reply_text("Latest entry removed." if removed else "No entries to remove.")

def main():
    init()
    app = Application.builder().token(os.environ["TELEGRAM_BOT_TOKEN"]).build()
    for name, handler in [("start",start),("help",start),("beer",beer),("stats",stats),("undo",undo)]:
        app.add_handler(CommandHandler(name,handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND,natural))
    if os.getenv("RENDER_EXTERNAL_URL"):
        app.run_webhook(listen="0.0.0.0", port=int(os.getenv("PORT", "10000")),
                        url_path="telegram", webhook_url=os.environ["RENDER_EXTERNAL_URL"] + "/telegram",
                        secret_token=os.environ["WEBHOOK_SECRET"], allowed_updates=["message"])
    else:
        app.run_polling(allowed_updates=["message"])

if __name__ == "__main__":
    main()
