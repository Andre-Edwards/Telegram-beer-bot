import os
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch
import psycopg
from telegram import InlineKeyboardMarkup, InlineKeyboardButton, ForceReply
from telegram.error import BadRequest, NetworkError, RetryAfter
from telegram.ext import ExtBot
import message_cleanup as cleanup


class Classification(unittest.IsolatedAsyncioTestCase):
    async def test_only_temporary_text_is_queued(self):
        db=MagicMock()
        bot=cleanup.CleanupBot(token='123:test',cleanup_db=db)
        msg=NS(text='Saved',chat_id=-100,message_id=1,reply_markup=None)
        with patch.object(ExtBot,'send_message',new_callable=AsyncMock,return_value=msg),patch.object(cleanup,'schedule') as schedule:
            await bot.send_message(-100,'Saved')
            schedule.assert_called_once()
        with patch.object(ExtBot,'send_message',new_callable=AsyncMock,return_value=msg),patch.object(cleanup,'schedule') as schedule:
            await bot.send_message(-100,'Reply',reply_markup=ForceReply())
            schedule.assert_not_called()
        for markup,text in [(ForceReply(), 'Reply'),(InlineKeyboardMarkup([[InlineKeyboardButton('Go',callback_data='go')]]),'Menu'),(None,None)]:
            with patch.object(cleanup,'schedule') as schedule:
                bot.queue_text(NS(text=text,chat_id=-100,message_id=1,reply_markup=markup))
                schedule.assert_not_called()


@unittest.skipUnless(os.getenv('SESSION_TEST_DATABASE_URL'),'Requires isolated PostgreSQL')
class Queue(unittest.IsolatedAsyncioTestCase):
    def db(self):
        return psycopg.connect(os.environ['SESSION_TEST_DATABASE_URL'],options='-c search_path=cleanup_test')

    async def asyncSetUp(self):
        with psycopg.connect(os.environ['SESSION_TEST_DATABASE_URL']) as conn:
            conn.execute('DROP SCHEMA IF EXISTS cleanup_test CASCADE; CREATE SCHEMA cleanup_test')
        with self.db() as conn:
            cleanup.init(conn)
        self.bot=NS(get_chat=AsyncMock(return_value=NS(pinned_message=None)),delete_message=AsyncMock())

    def due(self, mid=1):
        with self.db() as conn:
            cleanup.schedule(conn,-100,[mid],delay=0)

    def rows(self):
        with self.db() as conn:
            return conn.execute('SELECT message_id,attempts FROM bot_message_cleanup ORDER BY message_id').fetchall()

    async def test_thirty_second_delay_and_restart_persistence(self):
        with self.db() as conn:
            cleanup.schedule(conn,-100,[1])
            seconds=conn.execute('SELECT extract(epoch FROM due_at-now()) FROM bot_message_cleanup').fetchone()[0]
            self.assertEqual(seconds,30)
        await cleanup.sweep(self.bot,self.db)
        self.bot.delete_message.assert_not_awaited()
        with self.db() as conn:
            conn.execute("UPDATE bot_message_cleanup SET due_at=now()-interval '1 second'")
        await cleanup.sweep(self.bot,self.db)
        self.bot.delete_message.assert_awaited_once_with(chat_id=-100,message_id=1)
        self.assertEqual(self.rows(),[])

    async def test_deleted_and_pinned_messages_are_not_retried(self):
        self.due()
        self.bot.delete_message.side_effect=BadRequest('Message to delete not found')
        await cleanup.sweep(self.bot,self.db)
        self.assertEqual(self.rows(),[])
        self.due(2)
        self.bot.get_chat.return_value=NS(pinned_message=NS(message_id=2))
        self.bot.delete_message.reset_mock()
        await cleanup.sweep(self.bot,self.db)
        self.bot.delete_message.assert_not_awaited()
        self.assertEqual(self.rows(),[])

    async def test_network_errors_and_rate_limits_are_rescheduled(self):
        for error in (NetworkError('offline'),RetryAfter(5)):
            self.due()
            self.bot.delete_message.side_effect=error
            await cleanup.sweep(self.bot,self.db)
            self.assertEqual(self.rows(),[(1,1)])
            with self.db() as conn:
                conn.execute('DELETE FROM bot_message_cleanup')
