import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import psycopg
from PIL import Image
import group_sessions as sessions
from session_card import session_card


class Scoring(unittest.TestCase):
    def test_first_crossing_not_largest_total(self):
        s = {'mode': 'race', 'target': 3, 'team_a':'Amber','team_b':'Stout'}
        result = sessions.calculate(s, [(1,'Alice',0),(2,'Bob',1)], [(1,3),(2,10)])
        self.assertEqual(result['winner'], 'Alice')
        self.assertEqual(result['rows'][0], ('Bob', 10))
        # Removing the early entry changes the result based on remaining records.
        self.assertEqual(sessions.calculate(s, [(1,'Alice',0),(2,'Bob',1)], [(2,10)])['winner'], 'Bob')

    def test_all_modes_render(self):
        for mode in sessions.MODES:
            s = {'id':1,'mode':mode,'target':10,'status':'active','team_a':'Amber','team_b':'Stout'}
            s.update(sessions.calculate(s,[(1,'A very long participant name '*8,0),(2,'Bob',1)],[(1,3),(2,7)]))
            self.assertEqual(Image.open(session_card(s)).size, (900,1000))


@unittest.skipUnless(os.getenv('SESSION_TEST_DATABASE_URL'), 'Set SESSION_TEST_DATABASE_URL to an isolated PostgreSQL database')
class DatabaseFlows(unittest.IsolatedAsyncioTestCase):
    def db(self):
        return psycopg.connect(os.environ['SESSION_TEST_DATABASE_URL'], options='-c search_path=session_test')

    async def asyncSetUp(self):
        with psycopg.connect(os.environ['SESSION_TEST_DATABASE_URL']) as conn:
            conn.execute('DROP SCHEMA IF EXISTS session_test CASCADE; CREATE SCHEMA session_test')
        with self.db() as conn:
            conn.execute('''CREATE TABLE logs(chat_id BIGINT,message_id BIGINT,user_id BIGINT,name TEXT,
                quantity INTEGER,created_at TIMESTAMPTZ DEFAULT now(),PRIMARY KEY(chat_id,message_id))''')
            sessions.init(conn)
            sessions.init(conn)  # Upgrade/startup is repeatable.
        self.bot = SimpleNamespace(edit_message_media=AsyncMock(), send_photo=AsyncMock(return_value=SimpleNamespace(message_id=999)),pin_chat_message=AsyncMock())
        self.context = SimpleNamespace(bot=self.bot)

    def event(self, sid, action, uid=1, chat=-100):
        return SimpleNamespace(effective_chat=SimpleNamespace(id=chat),
            effective_user=SimpleNamespace(id=uid, full_name=f'User {uid}'),
            callback_query=SimpleNamespace(data=f'session:{sid}:{action}', answer=AsyncMock(),
                edit_message_reply_markup=AsyncMock(), message=SimpleNamespace(reply_text=AsyncMock())))

    def create(self, mode):
        with self.db() as conn:
            return conn.execute('INSERT INTO beer_sessions(chat_id,mode,target) VALUES(-100,%s,3) RETURNING id',(mode,)).fetchone()[0]

    async def action(self, sid, action, uid=1, admin=True, chat=-100):
        event = self.event(sid,action,uid,chat)
        await sessions.callback(event,self.context,self.db,AsyncMock(return_value=admin))
        return event

    def record(self, mid, uid, quantity):
        with self.db() as conn:
            conn.execute('INSERT INTO logs(chat_id,message_id,user_id,name,quantity) VALUES(-100,%s,%s,%s,%s)', (mid,uid,f'User {uid}',quantity))
            sessions.attach_entry(conn,-100,mid,uid)
            sessions.attach_entry(conn,-100,mid,uid)  # Redelivery doesn't double count.

    def state(self, sid):
        with self.db() as conn:
            return sessions.load(conn,-100,sid)

    async def test_three_modes_lifecycle_corrections_and_old_buttons(self):
        mid = 0
        for mode in sessions.MODES:
            sid = self.create(mode)
            await self.action(sid,'join0',1)
            await self.action(sid,'join1',2)
            mid += 1
            self.record(mid,1,99)  # Lobby entries excluded.
            await self.action(sid,'start')
            await self.action(sid,'join0',3)  # Membership freezes after Start.
            self.assertEqual(self.state(sid)['members'],2)
            mid += 1
            if mode == 'battle':
                self.record(mid,3,99)  # Team battle still requires joining.
            mid += 1
            first = mid
            self.record(mid,1,3)
            mid += 1
            self.record(mid,2,4)
            s = self.state(sid)
            self.assertEqual(s['total'],7)
            self.assertEqual(s['winner'], {'shared':'Everyone','race':'User 1','battle':'Amber'}[mode])
            await self.action(sid,'end')
            self.assertEqual(self.state(sid)['status'],'active')
            await self.action(sid,'confirm',admin=False)
            self.assertEqual(self.state(sid)['status'],'active')
            await self.action(sid,'confirm')
            self.assertEqual(self.state(sid)['status'],'ended')
            mid += 1
            self.record(mid,1,50)  # Ended sessions stop counting.
            self.assertEqual(self.state(sid)['total'],7)
            with self.db() as conn:
                self.assertEqual(sessions.affected_sessions(conn,-100,message_id=first),[sid])
                conn.execute('DELETE FROM logs WHERE chat_id=-100 AND message_id=%s',(first,))
            self.assertEqual(self.state(sid)['total'],4)
            self.assertFalse(self.state(sid)['result_confirmed'])
            await self.action(sid,'confirm')
            self.assertTrue(self.state(sid)['result_confirmed'])
            self.assertEqual(self.state(sid)['winner'], {'shared':'Everyone','race':'User 2','battle':'Stout'}[mode])
            await self.action(sid,'start')
            self.assertEqual(self.state(sid)['status'],'ended')

    async def test_authorization_chat_scope_and_empty_teams(self):
        sid = self.create('battle')
        await self.action(sid,'start')
        self.assertEqual(self.state(sid)['status'],'lobby')
        await self.action(sid,'join0',1,chat=-200)
        self.assertEqual(self.state(sid)['members'],0)
        await self.action(sid,'join0',1)
        await self.action(sid,'start')
        self.assertEqual(self.state(sid)['status'],'lobby')
        await self.action(sid,'join1',2)
        await self.action(sid,'start',admin=False)
        self.assertEqual(self.state(sid)['status'],'lobby')
        await self.action(sid,'start')
        self.assertEqual(self.state(sid)['status'],'active')
        with self.assertRaises(psycopg.errors.UniqueViolation):
            self.create('race')

    async def test_race_counts_everyone_without_joining(self):
        sid=self.create('race')
        self.record(10,1,50)  # Lobby records must not count.
        await self.action(sid,'start')
        self.assertEqual(self.state(sid)['status'],'active')
        self.assertEqual(self.state(sid)['members'],0)
        self.record(11,1,2)
        self.record(12,2,3)
        self.assertEqual(self.state(sid)['members'],2)
        self.assertEqual(self.state(sid)['total'],5)
        self.assertEqual(self.state(sid)['winner'],'User 2')
        # Tagged people can share a message and are each admitted automatically.
        self.record(13,3,1)
        self.record(13,4,2)
        self.assertEqual(self.state(sid)['members'],4)
        self.assertEqual(self.state(sid)['total'],8)
        with self.db() as conn:
            conn.execute('DELETE FROM logs WHERE chat_id=-100 AND message_id=13 AND user_id=3')
        self.assertEqual(self.state(sid)['total'],7)
        await self.action(sid,'confirm')
        self.record(14,5,5)
        self.assertEqual(self.state(sid)['members'],4)
        self.assertEqual(self.state(sid)['total'],7)

    async def test_shared_counts_everyone_without_joining(self):
        sid=self.create('shared')
        self.record(10,1,50)  # Lobby records must not count.
        await self.action(sid,'start')
        self.assertEqual(self.state(sid)['status'],'active')
        self.assertEqual(self.state(sid)['members'],0)
        self.record(11,1,2)
        self.record(12,2,3)
        self.assertEqual(self.state(sid)['members'],2)
        self.assertEqual(self.state(sid)['total'],5)
        self.assertEqual(self.state(sid)['winner'],'Everyone')
        # Tagged people can share a message and are each admitted automatically.
        self.record(13,3,1)
        self.record(13,4,2)
        self.assertEqual(self.state(sid)['members'],4)
        self.assertEqual(self.state(sid)['total'],8)
        with self.db() as conn:
            conn.execute('DELETE FROM logs WHERE chat_id=-100 AND message_id=13 AND user_id=3')
        self.assertEqual(self.state(sid)['total'],7)
        await self.action(sid,'confirm')
        self.record(14,5,5)
        self.assertEqual(self.state(sid)['members'],4)
        self.assertEqual(self.state(sid)['total'],7)

    async def test_pin_creation_and_recovery(self):
        sid = self.create('shared')
        await sessions.refresh(-100,self.bot,self.db,sid,pin=True)
        self.bot.pin_chat_message.assert_awaited_once_with(-100,999,disable_notification=True)
        self.assertEqual(self.state(sid)['pinned_id'],999)


if __name__ == '__main__':
    unittest.main()
