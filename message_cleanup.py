"""Durable deletion of temporary bot text; interactive messages stay until handled."""
import asyncio
import logging
from telegram import InlineKeyboardMarkup, ForceReply
from telegram.ext import ExtBot
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter

logger = logging.getLogger(__name__)
DELAY = 10


def init(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS bot_message_cleanup (
        chat_id BIGINT, message_id BIGINT, due_at TIMESTAMPTZ NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(chat_id,message_id));
        CREATE INDEX IF NOT EXISTS bot_message_cleanup_due ON bot_message_cleanup(due_at)''')


def schedule(conn, chat, messages, delay=DELAY):
    for mid in messages:
        conn.execute('''INSERT INTO bot_message_cleanup(chat_id,message_id,due_at)
            VALUES(%s,%s,now()+%s*interval '1 second')
            ON CONFLICT(chat_id,message_id) DO NOTHING''',(chat,mid,delay))


class CleanupBot(ExtBot):
    __slots__ = ('cleanup_db',)

    def __init__(self, *args, cleanup_db, **kwargs):
        super().__init__(*args, **kwargs)
        object.__setattr__(self, 'cleanup_db', cleanup_db)

    def queue_text(self, msg):
        if not getattr(msg,'text',None):
            return
        if isinstance(msg.reply_markup,(InlineKeyboardMarkup,ForceReply)):
            return
        try:
            with self.cleanup_db() as conn:
                schedule(conn,msg.chat_id,[msg.message_id])
        except Exception:
            # Never report a successfully sent message as failed or re-send it.
            logger.warning('Could not queue temporary message cleanup')

    async def send_message(self, *args, **kwargs):
        msg=await super().send_message(*args,**kwargs)
        # Telegram returns inline markup only, not ForceReply, on Message objects.
        if not isinstance(kwargs.get('reply_markup'),(InlineKeyboardMarkup,ForceReply)):
            self.queue_text(msg)
        return msg

    async def edit_message_text(self, *args, **kwargs):
        msg=await super().edit_message_text(*args,**kwargs)
        if msg is not True:
            self.queue_text(msg)
        return msg


async def sweep(bot, db):
    with db() as conn:
        rows=conn.execute('''SELECT chat_id,message_id,attempts FROM bot_message_cleanup
            WHERE due_at<=now() ORDER BY due_at LIMIT 50''').fetchall()
    for chat,mid,attempts in rows:
        retry=None
        try:
            # A message may have been pinned manually since it was queued.
            info=await bot.get_chat(chat)
            pinned=getattr(info,'pinned_message',None)
            if pinned is None or pinned.message_id!=mid:
                await bot.delete_message(chat_id=chat,message_id=mid)
        except RetryAfter as exc:
            seconds=exc.retry_after.total_seconds() if hasattr(exc.retry_after,'total_seconds') else exc.retry_after
            retry=max(5,int(seconds)+1)
        except (BadRequest,Forbidden):
            # Already deleted, too old, or permission revoked; avoid an endless retry loop.
            logger.info('Temporary message cleanup unavailable in chat %s',chat)
        except NetworkError:
            if attempts<3:
                retry=30*(attempts+1)
        with db() as conn:
            if retry is None:
                conn.execute('DELETE FROM bot_message_cleanup WHERE chat_id=%s AND message_id=%s',(chat,mid))
            else:
                conn.execute("UPDATE bot_message_cleanup SET due_at=now()+%s*interval '1 second',attempts=attempts+1 WHERE chat_id=%s AND message_id=%s",(retry,chat,mid))


async def run(bot, db):
    while True:
        try:
            await sweep(bot,db)
        except Exception:
            logger.warning('Temporary message cleanup will retry')
        await asyncio.sleep(2)


def start(app, db):
    app.bot_data['message_cleanup_task']=asyncio.create_task(run(app.bot,db))


async def stop(app):
    task=app.bot_data.pop('message_cleanup_task',None)
    if task:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
