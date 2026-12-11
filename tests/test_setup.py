import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
import psycopg
import group_sessions
import session_setup as wizard


@unittest.skipUnless(os.getenv('SESSION_TEST_DATABASE_URL'), 'Requires isolated PostgreSQL')
class SetupFlows(unittest.IsolatedAsyncioTestCase):
    def db(self):
        return psycopg.connect(os.environ['SESSION_TEST_DATABASE_URL'], options='-c search_path=setup_test')

    async def asyncSetUp(self):
        with psycopg.connect(os.environ['SESSION_TEST_DATABASE_URL']) as conn:
            conn.execute('DROP SCHEMA IF EXISTS setup_test CASCADE; CREATE SCHEMA setup_test')
        with self.db() as conn:
            conn.execute('CREATE TABLE logs(chat_id BIGINT,message_id BIGINT,user_id BIGINT,quantity INTEGER,PRIMARY KEY(chat_id,message_id))')
            group_sessions.init(conn)
            wizard.init(conn)
        self.bot = SimpleNamespace(edit_message_text=AsyncMock(),send_message=AsyncMock(return_value=SimpleNamespace(message_id=200)),
            send_photo=AsyncMock(return_value=SimpleNamespace(message_id=300)),pin_chat_message=AsyncMock())
        self.ctx=SimpleNamespace(bot=self.bot)
        self.admin=AsyncMock(return_value=True)

    def event(self, data='setup:new', user=1,chat=-100):
        msg=SimpleNamespace(reply_text=AsyncMock(return_value=SimpleNamespace(message_id=100)))
        q=SimpleNamespace(data=data,answer=AsyncMock(),edit_message_text=AsyncMock(),message=msg)
        return SimpleNamespace(callback_query=q,effective_message=msg,effective_chat=SimpleNamespace(id=chat),effective_user=SimpleNamespace(id=user))

    def draft(self):
        return wizard.read(self.db,-100,1)

    async def click(self, action):
        d=self.draft()
        event=self.event(f"setup:{d['token']}:{action}")
        await wizard.callback(event,self.ctx,self.db,self.admin)
        return event

    async def respond(self, value, prompt=200):
        event=self.event()
        event.effective_message.text=value
        event.effective_message.reply_to_message=SimpleNamespace(message_id=prompt)
        return await wizard.reply(event,self.ctx,self.db,self.admin)

    async def test_all_preset_modes_create_once(self):
        for mode in group_sessions.MODES:
            await wizard.begin(self.event(),self.ctx,self.db,self.admin)
            await self.click(mode)
            await self.click('20')
            if mode=='battle':
                await self.click('review')
            await self.click('create')
            await self.click('create')
            with self.db() as conn:
                rows=conn.execute("SELECT mode,target,team_a,team_b FROM beer_sessions WHERE status='lobby'").fetchall()
                self.assertEqual(rows,[(mode,20,'Amber','Stout')])
                conn.execute("UPDATE beer_sessions SET status='ended'")
            self.assertEqual(self.draft()['step'],'done')

    async def test_custom_values_back_cancel_and_unrelated_text(self):
        await wizard.begin(self.event(),self.ctx,self.db,self.admin)
        await self.click('battle')
        await self.click('custom')
        self.assertFalse(await self.respond('1 beer',prompt=999))
        for value in ('0','-1','100001','1 beer','abc'):
            self.assertTrue(await self.respond(value))
            self.assertEqual(self.draft()['step'],'custom')
        await self.respond('42')
        await self.click('name0')
        await self.respond('Stout')
        self.assertEqual(self.draft()['step'],'name0')
        await self.respond('Golden team')
        self.assertEqual(self.draft()['teams'][0],'Golden team')
        await self.click('review')
        await self.click('back')
        self.assertEqual(self.draft()['step'],'teams')
        await self.click('cancel')
        self.assertTrue(await self.respond('1 beer'))
        self.assertEqual(self.draft()['step'],'cancelled')
        with self.db() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM beer_sessions').fetchone()[0],0)

    async def test_ownership_chat_scope_expiry_and_revoked_admin(self):
        await wizard.begin(self.event(),self.ctx,self.db,self.admin)
        token=self.draft()['token']
        for event in (self.event(f'setup:{token}:race',user=2),self.event(f'setup:{token}:race',chat=-200)):
            await wizard.callback(event,self.ctx,self.db,self.admin)
            self.assertTrue(event.callback_query.answer.call_args.kwargs['show_alert'])
        await wizard.callback(self.event(f'setup:{token}:race'),self.ctx,self.db,AsyncMock(return_value=False))
        self.assertEqual(self.draft()['step'],'mode')
        d=self.draft(); d['expires']=0; wizard.save(self.db,-100,1,d)
        await self.click('race')
        self.assertEqual(self.draft()['step'],'mode')

    async def test_two_admins_cannot_create_two_lobbies(self):
        await wizard.begin(self.event(),self.ctx,self.db,self.admin)
        await self.click('shared'); await self.click('10')
        with self.db() as conn:
            conn.execute("INSERT INTO beer_sessions(chat_id,mode,target) VALUES(-100,'race',5)")
        await self.click('create')
        with self.db() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM beer_sessions').fetchone()[0],1)
        self.bot.send_photo.assert_not_awaited()
