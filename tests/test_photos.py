import io
import json
import os
import unittest
import zipfile
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
import psycopg
from telegram import User, MessageEntity
from telegram.error import BadRequest
import bot
import group_sessions
import photo_diary as photos


def user(uid=1, name='Andre', username='andre'):
    return User(uid,name,False,username=username)


def message(text=None,caption=None,entities=(),mid=100,chat=-100,album=None):
    return NS(text=text,caption=caption,entities=entities,caption_entities=entities,
        message_id=mid,chat_id=chat,reply_to_message=None,media_group_id=album,
        photo=[NS(file_id=f'file-{mid}')],date=datetime(2026,12,11,tzinfo=timezone.utc),
        reply_text=AsyncMock(return_value=NS(message_id=mid+1000)),reply_document=AsyncMock())


def event(msg,actor=None):
    return NS(effective_message=msg,effective_chat=NS(id=msg.chat_id,type='supergroup'),
        effective_user=actor or user(),callback_query=None)


class Parsing(unittest.TestCase):
    def test_tagged_and_plain_counts(self):
        self.assertEqual(photos.parse_counts(message('@sam 2, @me 1'))[0],[('sam',2),('me',1)])
        self.assertEqual(photos.parse_counts(message('3'),plain=True)[0],[('me',3)])
        self.assertIsNone(photos.parse_counts(message('hello'))[0])
        for text in ('@sam 0','@me 101','@sam -2','@sam 2 rubbish','@sam 9999'):
            with self.assertRaises(ValueError): photos.parse_counts(message(text))

    def test_telegram_text_mention_utf16(self):
        name='Sam 🍺'
        entity=MessageEntity('text_mention',offset=0,length=len(name.encode('utf-16-le'))//2,user=user(2,'Sam',None))
        parts,users=photos.parse_counts(message(name+' 2 @me 1',entities=(entity,)))
        self.assertEqual(parts,[('uid2',2),('me',1)])
        self.assertEqual(users['uid2'].id,2)


@unittest.skipUnless(os.getenv('SESSION_TEST_DATABASE_URL'),'Requires isolated PostgreSQL')
class PhotoFlows(unittest.IsolatedAsyncioTestCase):
    def db(self):
        return psycopg.connect(os.environ['SESSION_TEST_DATABASE_URL'],options='-c search_path=photo_test')

    async def asyncSetUp(self):
        with psycopg.connect(os.environ['SESSION_TEST_DATABASE_URL']) as conn:
            conn.execute('DROP SCHEMA IF EXISTS photo_test CASCADE; CREATE SCHEMA photo_test')
        with self.db() as conn:
            conn.execute('''CREATE TABLE logs(chat_id BIGINT,message_id BIGINT,user_id BIGINT,name TEXT,
                quantity INTEGER CHECK(quantity BETWEEN 1 AND 100),created_at TIMESTAMPTZ DEFAULT now(),PRIMARY KEY(chat_id,message_id));
                INSERT INTO logs VALUES(-100,9,1,'Andre',2,now());
                CREATE TABLE beer_sessions(id BIGSERIAL PRIMARY KEY,chat_id BIGINT,mode TEXT,target INTEGER,status TEXT DEFAULT 'lobby',
                team_a TEXT DEFAULT 'Amber',team_b TEXT DEFAULT 'Stout',pinned_id BIGINT,started_at TIMESTAMPTZ,ended_at TIMESTAMPTZ);
                INSERT INTO beer_sessions(chat_id,mode,target,status) VALUES(-100,'shared',10,'active');
                CREATE TABLE beer_session_entries(id BIGSERIAL PRIMARY KEY, session_id BIGINT REFERENCES beer_sessions(id),chat_id BIGINT,message_id BIGINT,
                UNIQUE(chat_id,message_id),FOREIGN KEY(chat_id,message_id) REFERENCES logs(chat_id,message_id) ON DELETE CASCADE);
                INSERT INTO beer_session_entries(session_id,chat_id,message_id) VALUES(1,-100,9)''')
            group_sessions.init(conn)
            photos.init(conn)
            # Repeated startup must preserve old data and not alter the upgraded keys.
            group_sessions.init(conn)
            photos.init(conn)
            conn.execute("INSERT INTO beer_session_members VALUES(1,1,'Andre',0),(1,2,'Sam',1)")
            photos.remember(conn,-100,user())
            photos.remember(conn,-100,user(2,'Sam','sam'))
        async def member(chat,uid):
            return NS(status='member',user=user(uid,'Sam' if uid==2 else 'Andre','sam' if uid==2 else 'andre'))
        self.ctx=NS(bot=NS(get_chat_member=AsyncMock(side_effect=member),get_file=AsyncMock()),application=NS(bot_data={}))
        self.refresh=AsyncMock()

    def rows(self):
        with self.db() as conn:
            return conn.execute('SELECT message_id,user_id,quantity,recorded_by FROM logs ORDER BY message_id,user_id').fetchall()

    async def test_migration_multi_person_session_and_targeted_undo(self):
        self.assertEqual(self.rows(),[(9,1,2,1)])
        ev=event(message('@sam 2 @me 1'))
        await photos.text(ev,self.ctx,self.db,self.refresh)
        await photos.text(ev,self.ctx,self.db,self.refresh)
        self.assertEqual(self.rows(),[(9,1,2,1),(100,1,1,1),(100,2,2,1)])
        with self.db() as conn:
            self.assertEqual(group_sessions.load(conn,-100)['total'],5)
        with patch.object(bot,'db',self.db),patch.object(bot,'safe_refresh',self.refresh):
            await bot.undo(event(message('/undo',mid=101)),self.ctx)
        self.assertEqual(self.rows(),[(9,1,2,1),(100,2,2,1)])
        # Replaying a tag message after an undo must not recreate it.
        await photos.text(ev,self.ctx,self.db,self.refresh)
        self.assertEqual(self.rows(),[(9,1,2,1),(100,2,2,1)])
        with self.db() as conn:
            self.assertEqual(group_sessions.load(conn,-100)['total'],4)

    async def test_album_one_prompt_every_image_and_reply_author_me(self):
        first=event(message(mid=20,album='abc'))
        second=event(message(mid=21,album='abc'))
        await photos.receive(first,self.ctx,self.db,self.refresh)
        await photos.receive(second,self.ctx,self.db,self.refresh)
        first.effective_message.reply_text.assert_awaited_once()
        second.effective_message.reply_text.assert_not_awaited()
        reply=message('@me 3',mid=22); reply.reply_to_message=NS(message_id=1020)
        await photos.text(event(reply,user(2,'Sam','sam')),self.ctx,self.db,self.refresh)
        self.assertEqual(self.rows(),[(9,1,2,1),(20,2,3,2)])
        with self.db() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM diary_images').fetchone()[0],2)
            self.assertEqual(photos.source_message(conn,-100,21),20)
            self.assertEqual(photos.source_message(conn,-100,22),20)
            self.assertEqual(conn.execute('SELECT message_id FROM bot_message_cleanup').fetchall(),[(1020,)])
        # A later number button cannot count this album again.
        ev=event(message(mid=1020)); ev.callback_query=NS(data='photo:1:2',answer=AsyncMock(),message=ev.effective_message)
        await photos.callback(ev,self.ctx,self.db,self.refresh)
        self.assertEqual(len(self.rows()),2)

    async def test_unknown_or_changed_user_never_partially_logs(self):
        for value in ('@me 1 @unknown 2','@sam 99 @sam 2'):
            await photos.text(event(message(value)),self.ctx,self.db,self.refresh)
            self.assertEqual(len(self.rows()),1)
        self.ctx.bot.get_chat_member=AsyncMock(return_value=NS(status='member',user=user(2,'Sam','newname')))
        await photos.text(event(message('@sam 2')),self.ctx,self.db,self.refresh)
        self.assertEqual(len(self.rows()),1)

    async def test_photo_skip_and_cross_chat_callbacks(self):
        await photos.receive(event(message(mid=20)),self.ctx,self.db,self.refresh)
        ev=event(message(mid=1020,chat=-200));ev.callback_query=NS(data='photo:1:2',answer=AsyncMock(),message=ev.effective_message)
        await photos.callback(ev,self.ctx,self.db,self.refresh)
        self.assertEqual(len(self.rows()),1)
        ev=event(message(mid=1020));ev.callback_query=NS(data='photo:1:skip',answer=AsyncMock(),message=ev.effective_message)
        await photos.callback(ev,self.ctx,self.db,self.refresh)
        with self.db() as conn:
            self.assertEqual(conn.execute('SELECT status FROM photo_batches').fetchone()[0],'skipped')
            self.assertEqual(conn.execute('SELECT count(*) FROM diary_images').fetchone()[0],1)

    async def test_zip_parts_scope_manifest_and_missing_files(self):
        for mid in (20,21,22):
            await photos.receive(event(message(mid=mid)),self.ctx,self.db,self.refresh)
        await photos.receive(event(message(mid=23,chat=-200)),self.ctx,self.db,self.refresh)
        async def get_file(fid):
            if fid=='file-22': raise BadRequest('unavailable')
            return NS(file_size=8,download_as_bytearray=AsyncMock(return_value=b'JPEGDATA'))
        self.ctx.bot.get_file=AsyncMock(side_effect=get_file)
        ev=event(message('/exportphotos',mid=30))
        archives=[]
        async def sent(handle,**kwargs):
            archives.append(handle.read())
        ev.effective_message.reply_document=AsyncMock(side_effect=sent)
        with patch.object(photos,'EXPORT_LIMIT',64):
            await photos.export(ev,self.ctx,self.db,1)
        indexes=[]; images=[]
        for payload in archives:
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                indexes.extend(json.loads(archive.read('index.json')))
                images.extend(n for n in archive.namelist() if n!='index.json')
        self.assertEqual(len(archives),2)
        self.assertEqual(len(images),2)
        self.assertEqual([x['message_id'] for x in indexes],[20,21,22])
        self.assertIn('error',indexes[-1])
        self.assertNotIn('file-23',[c.args[0] for c in self.ctx.bot.get_file.call_args_list])

    async def test_previous_counts_are_personal_scoped_and_idempotent(self):
        first=event(message(mid=20,caption='@sam 2 @me 1'))
        await photos.receive(first,self.ctx,self.db,self.refresh)
        await photos.receive(event(message(mid=21)),self.ctx,self.db,self.refresh)
        ev=event(message(mid=1021)); ev.callback_query=NS(data='photo:2:previous',answer=AsyncMock(),message=ev.effective_message)
        await photos.callback(ev,self.ctx,self.db,self.refresh)
        await photos.callback(ev,self.ctx,self.db,self.refresh)
        self.assertEqual([r for r in self.rows() if r[0]==21],[(21,1,1,1),(21,2,2,1)])
        await photos.receive(event(message(mid=22)),self.ctx,self.db,self.refresh)
        ev=event(message(mid=1022),user(2,'Sam','sam'));ev.callback_query=NS(data='photo:3:previous',answer=AsyncMock(),message=ev.effective_message)
        await photos.callback(ev,self.ctx,self.db,self.refresh)
        self.assertFalse(any(r[0]==22 for r in self.rows()))
        with self.db() as conn:
            self.assertEqual(conn.execute('SELECT status FROM photo_batches WHERE id=3').fetchone()[0],'pending')

    async def test_attribution_teams_people_fallback_and_safe_paths(self):
        await photos.receive(event(message(mid=20,caption='@sam 2 @me 1')),self.ctx,self.db,self.refresh)
        with self.db() as conn:
            conn.execute("UPDATE beer_sessions SET mode='battle',team_a='../Amber/Team',team_b='Stout' WHERE id=1")
            groups=photos.attribution(conn,-100,20,1,1)
            self.assertEqual({g['label'] for g in groups},{'../Amber/Team','Stout'})
            self.assertTrue(all(g['kind']=='teams' and '..' not in g['folder'] for g in groups))
            conn.execute("UPDATE beer_sessions SET mode='race' WHERE id=1")
            groups=photos.attribution(conn,-100,20,1,1)
            self.assertEqual({g['label'] for g in groups},{'Sam','Andre'})
            self.assertTrue(all(g['kind']=='people' for g in groups))
            conn.execute('DELETE FROM logs WHERE message_id=20')
            groups=photos.attribution(conn,-100,20,1,1)
            self.assertEqual(len(groups),1)
            self.assertEqual(groups[0]['basis'],'uploader')
            self.assertEqual(groups[0]['label'],'Andre')

    async def test_short_prompt_replaces_download_with_previous(self):
        ev=event(message(mid=20))
        await photos.receive(ev,self.ctx,self.db,self.refresh)
        args=ev.effective_message.reply_text.call_args
        self.assertLess(len(args.args[0]),80)
        buttons=[b for row in args.kwargs['reply_markup'].inline_keyboard for b in row]
        self.assertIn('Use previous',[b.text for b in buttons])
        self.assertFalse(any(b.callback_data.startswith('images:') for b in buttons))

    async def test_private_chat_cannot_log_for_other_people(self):
        ev=event(message('@sam 2',chat=1));ev.effective_chat.type='private'
        await photos.text(ev,self.ctx,self.db,self.refresh)
        self.assertEqual(len(self.rows()),1)
