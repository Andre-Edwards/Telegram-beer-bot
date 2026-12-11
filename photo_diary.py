"""Manual photo counts, multi-person attribution, and chat-scoped image exports."""
import asyncio
import json
import re
import tempfile
import zipfile
from pathlib import Path
from telegram import InlineKeyboardButton as Button, InlineKeyboardMarkup, ForceReply, User
from telegram.error import TelegramError
import group_sessions
import message_cleanup

HELP = ('Send a photo or album, then reply with a number for yourself, or '
        '@sam 2 @me 1 to split the counts. Any member can record for others. '
        '@me means you. Use previous repeats your last photo counts in this chat.')
EXPORT_LIMIT = 45 * 1024 * 1024
DOWNLOAD_LIMIT = 20 * 1024 * 1024
EXTENSIONS = {'image/jpeg':'.jpg','image/png':'.png','image/webp':'.webp'}


def init(conn):
    message_cleanup.init(conn)
    conn.execute('''CREATE TABLE IF NOT EXISTS diary_people (
        chat_id BIGINT, user_id BIGINT, username TEXT, name TEXT NOT NULL,
        PRIMARY KEY(chat_id,user_id));
        CREATE TABLE IF NOT EXISTS diary_receipts (
        chat_id BIGINT, message_id BIGINT, PRIMARY KEY(chat_id,message_id));
        INSERT INTO diary_receipts SELECT DISTINCT chat_id,message_id FROM logs ON CONFLICT DO NOTHING;
        CREATE TABLE IF NOT EXISTS photo_batches (
        id BIGSERIAL PRIMARY KEY, chat_id BIGINT NOT NULL, source_message BIGINT NOT NULL,
        album_key TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
        session_id BIGINT REFERENCES beer_sessions(id), UNIQUE(chat_id,album_key));
        CREATE TABLE IF NOT EXISTS diary_images (
        id BIGSERIAL PRIMARY KEY, batch_id BIGINT REFERENCES photo_batches(id),
        chat_id BIGINT NOT NULL, message_id BIGINT NOT NULL, uploader_id BIGINT NOT NULL,
        file_id TEXT NOT NULL, extension TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL,
        UNIQUE(chat_id,message_id));
        CREATE TABLE IF NOT EXISTS photo_prompts (
        chat_id BIGINT, message_id BIGINT, batch_id BIGINT REFERENCES photo_batches(id),
        PRIMARY KEY(chat_id,message_id));
        CREATE TABLE IF NOT EXISTS photo_count_replies (
        chat_id BIGINT, message_id BIGINT, source_message BIGINT, PRIMARY KEY(chat_id,message_id));''')


def remember(conn, chat_id, user):
    if not user or user.is_bot:
        return
    username = user.username.lower() if user.username else None
    if username:
        conn.execute('UPDATE diary_people SET username=NULL WHERE chat_id=%s AND username=%s AND user_id<>%s',
                     (chat_id,username,user.id))
    conn.execute('''INSERT INTO diary_people VALUES(%s,%s,%s,%s)
        ON CONFLICT(chat_id,user_id) DO UPDATE SET username=EXCLUDED.username,name=EXCLUDED.name''',
        (chat_id,user.id,username,user.full_name))


async def observe(update, context, db):
    if update.effective_chat and update.effective_user:
        with db() as conn:
            remember(conn,update.effective_chat.id,update.effective_user)


def parse_counts(message, plain=False):
    text = message.text or message.caption or ''
    entities = message.entities if message.text else message.caption_entities
    # Telegram entity offsets are UTF-16, including names containing emoji.
    encoded = text.encode('utf-16-le')
    users = {}
    for entity in sorted(entities or (),key=lambda e:e.offset,reverse=True):
        if entity.type == 'text_mention' and entity.user:
            key=f'uid{entity.user.id}'
            users[key]=entity.user
            encoded = encoded[:entity.offset*2] + ('@'+key).encode('utf-16-le') + encoded[(entity.offset+entity.length)*2:]
    text=encoded.decode('utf-16-le').strip()
    if plain and re.fullmatch(r'[0-9]{1,3}(?:\s+beers?)?',text,re.I):
        text='@me '+text.split()[0]
    if not text.startswith('@'):
        return None, users
    parts=[]
    while text:
        match=re.match(r'@([A-Za-z0-9_]+)\s+([0-9]{1,3})(?=$|[\s,;])',text)
        if not match:
            raise ValueError('Use @sam 2 @me 1, with a quantity from 1 to 100 for each person.')
        quantity=int(match[2])
        if not 1<=quantity<=100:
            raise ValueError('Each person needs a quantity from 1 to 100.')
        parts.append((match[1].lower(),quantity))
        text=text[match.end():].lstrip(' ,;\n\t')
    if len(parts)>30:
        raise ValueError('Please record at most 30 people per message.')
    return parts, users


async def resolve(update, context, db, parts, mentioned):
    chat=update.effective_chat
    resolved={}
    for tag, count in parts:
        if tag=='me':
            user=update.effective_user
        else:
            if chat.type not in ('group','supergroup'):
                raise ValueError('Tag other people in your shared group, not a private chat.')
            user=mentioned.get(tag)
            if not user:
                with db() as conn:
                    row=conn.execute('SELECT user_id FROM diary_people WHERE chat_id=%s AND username=%s', (chat.id,tag)).fetchone()
                if not row:
                    raise ValueError(f'I do not know @{tag} in this group yet. Ask them to send /start here, then try again.')
                uid=row[0]
            else:
                uid=user.id
            try:
                member=await context.bot.get_chat_member(chat.id,uid)
            except TelegramError:
                raise ValueError('I could not verify that person in this group. Check my group permissions and try again.')
            user=member.user
            if member.status in ('left','kicked') or (member.status=='restricted' and not member.is_member) or user.is_bot:
                raise ValueError('Counts can only be recorded for current, human group members.')
            if tag not in mentioned and (user.username or '').lower()!=tag:
                raise ValueError(f'@{tag} has changed username. Ask them to send /start and use their current tag.')
        previous=resolved.get(user.id,(user.full_name,0))[1]
        if previous+count>100:
            raise ValueError('Combined counts for one person cannot exceed 100 in a message.')
        resolved[user.id]=(user.full_name,previous+count)
    return [(uid,name,count) for uid,(name,count) in resolved.items()]


def save_counts(conn, chat, source, actor, counts, batch=None):
    if batch is not None:
        state=conn.execute('SELECT status FROM photo_batches WHERE id=%s AND chat_id=%s FOR UPDATE',(batch,chat)).fetchone()
        if not state or state[0]!='pending':
            return False
    added=conn.execute('INSERT INTO diary_receipts VALUES(%s,%s) ON CONFLICT DO NOTHING RETURNING message_id',(chat,source)).fetchone()
    if not added:
        return False
    for uid,name,count in counts:
        conn.execute('''INSERT INTO logs(chat_id,message_id,user_id,name,quantity,recorded_by)
            VALUES(%s,%s,%s,%s,%s,%s)''',(chat,source,uid,name,count,actor))
        group_sessions.attach_entry(conn,chat,source,uid)
    if batch is not None:
        conn.execute("UPDATE photo_batches SET status='logged' WHERE id=%s",(batch,))
        finish_prompts(conn,chat,batch)
    return True


def finish_prompts(conn, chat, batch):
    rows=conn.execute('SELECT message_id FROM photo_prompts WHERE chat_id=%s AND batch_id=%s',(chat,batch)).fetchall()
    message_cleanup.schedule(conn,chat,[row[0] for row in rows])


def source_message(conn, chat, message_id):
    row=conn.execute("""SELECT b.source_message FROM diary_images i JOIN photo_batches b ON b.id=i.batch_id
        WHERE i.chat_id=%s AND i.message_id=%s
        UNION SELECT source_message FROM photo_count_replies WHERE chat_id=%s AND message_id=%s
        UNION SELECT b.source_message FROM photo_prompts p JOIN photo_batches b ON b.id=p.batch_id
        WHERE p.chat_id=%s AND p.message_id=%s LIMIT 1""",
        (chat,message_id,chat,message_id,chat,message_id)).fetchone()
    return row[0] if row else message_id


async def log(update, context, db, refresh, parts, mentioned, batch=None):
    msg=update.effective_message
    try:
        counts=await resolve(update,context,db,parts,mentioned)
    except ValueError as exc:
        await msg.reply_text(str(exc))
        return
    chat=update.effective_chat.id
    source=msg.message_id
    with db() as conn:
        if batch is not None:
            row=conn.execute('SELECT source_message FROM photo_batches WHERE id=%s AND chat_id=%s',(batch,chat)).fetchone()
            if not row:
                return
            source=row[0]
        added=save_counts(conn,chat,source,update.effective_user.id,counts,batch)
        if added and batch is not None:
            conn.execute('INSERT INTO photo_count_replies VALUES(%s,%s,%s) ON CONFLICT DO NOTHING',
                         (chat,msg.message_id,source))
    if not added:
        await msg.reply_text('This photo or message has already been handled. Use /undo for your own count or ask an admin to /remove the original photo entry.')
        return
    summary='\n'.join(f'{name[:80]}: +{count}' for uid,name,count in counts)
    await msg.reply_text(f'Recorded by {update.effective_user.full_name}:\n{summary}\n/undo to correct your count.')
    await refresh(chat,context.bot)


def photo_buttons(batch):
    return InlineKeyboardMarkup([
        [Button(f'@me +{n}',callback_data=f'photo:{batch}:{n}') for n in (1,2,3)],
        [Button('Other / tag people',callback_data=f'photo:{batch}:reply'),Button('Keep image only',callback_data=f'photo:{batch}:skip')],
        [Button('Use previous',callback_data=f'photo:{batch}:previous')]])


async def receive(update, context, db, refresh):
    msg=update.effective_message
    if not update.effective_user or update.effective_user.is_bot:
        return
    file=msg.photo[-1] if msg.photo else msg.document
    extension='.jpg' if msg.photo else EXTENSIONS.get(file.mime_type)
    if not extension:
        return
    chat=msg.chat_id
    key='album:'+msg.media_group_id if msg.media_group_id else 'message:'+str(msg.message_id)
    with db() as conn:
        row=conn.execute('''INSERT INTO photo_batches(chat_id,source_message,album_key,session_id)
            VALUES(%s,%s,%s,(SELECT id FROM beer_sessions WHERE chat_id=%s AND status='active'))
            ON CONFLICT DO NOTHING RETURNING id''',(chat,msg.message_id,key,chat)).fetchone()
        fresh=bool(row)
        batch=row[0] if row else conn.execute('SELECT id FROM photo_batches WHERE chat_id=%s AND album_key=%s',(chat,key)).fetchone()[0]
        conn.execute('''INSERT INTO diary_images(batch_id,chat_id,message_id,uploader_id,file_id,extension,created_at)
            VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''',
            (batch,chat,msg.message_id,update.effective_user.id,file.file_id,extension,msg.date))
    if not fresh:
        return  # One count prompt per album, but every image is archived.
    prompt=await msg.reply_text('How many? Reply with a number or @sam 2 @me 1.',reply_markup=photo_buttons(batch))
    with db() as conn:
        conn.execute('INSERT INTO photo_prompts VALUES(%s,%s,%s) ON CONFLICT DO NOTHING',(chat,prompt.message_id,batch))
    try:
        parts,mentioned=parse_counts(msg,plain=True)
    except ValueError as exc:
        await msg.reply_text(str(exc))
        return
    if parts:
        await log(update,context,db,refresh,parts,mentioned,batch)


async def text(update, context, db, refresh):
    msg=update.effective_message
    batch=None
    if msg.reply_to_message:
        with db() as conn:
            row=conn.execute('''SELECT batch_id FROM photo_prompts WHERE chat_id=%s AND message_id=%s
                UNION SELECT batch_id FROM diary_images WHERE chat_id=%s AND message_id=%s LIMIT 1''',
                (msg.chat_id,msg.reply_to_message.message_id,msg.chat_id,msg.reply_to_message.message_id)).fetchone()
            batch=row[0] if row else None
    try:
        parts,mentioned=parse_counts(msg,plain=batch is not None)
    except ValueError as exc:
        await msg.reply_text(str(exc))
        return True
    if parts:
        await log(update,context,db,refresh,parts,mentioned,batch)
        return True
    if batch is not None:
        await msg.reply_text('Reply with a number for yourself, or @sam 2 @me 1. Use Keep image only to skip counting.')
        return True
    return False


async def callback(update, context, db, refresh):
    q=update.callback_query
    _,bid,action=q.data.split(':')
    batch=int(bid)
    chat=update.effective_chat.id
    await q.answer()
    with db() as conn:
        row=conn.execute('SELECT status FROM photo_batches WHERE id=%s AND chat_id=%s',(batch,chat)).fetchone()
    if not row or row[0]!='pending':
        await q.message.reply_text('This photo has already been handled.')
        return
    if action=='skip':
        with db() as conn:
            conn.execute("UPDATE photo_batches SET status='skipped' WHERE id=%s AND chat_id=%s AND status='pending'",(batch,chat))
            finish_prompts(conn,chat,batch)
        await q.message.reply_text('Image saved for export; no beers recorded.')
    elif action=='previous':
        with db() as conn:
            rows=conn.execute('''SELECT l.user_id,l.name,l.quantity FROM logs l
                JOIN photo_batches b ON b.chat_id=l.chat_id AND b.source_message=l.message_id
                WHERE b.id=(SELECT max(p.id) FROM photo_batches p JOIN logs previous
                    ON previous.chat_id=p.chat_id AND previous.message_id=p.source_message
                    WHERE p.chat_id=%s AND p.id<%s AND p.status='logged' AND previous.recorded_by=%s)
                AND l.recorded_by=%s ORDER BY l.user_id''',
                (chat,batch,update.effective_user.id,update.effective_user.id)).fetchall()
        if not rows:
            await q.message.reply_text('No previous photo counts for you here yet. Enter counts first.')
            return
        parts=[('me' if uid==update.effective_user.id else f'uid{uid}',count) for uid,name,count in rows]
        mentioned={f'uid{uid}':User(uid,name,False) for uid,name,count in rows if uid!=update.effective_user.id}
        await log(update,context,db,refresh,parts,mentioned,batch)
    elif action=='reply':
        prompt=await q.message.reply_text(
            f'<a href="tg://user?id={update.effective_user.id}">Your counts</a>: reply with 2, or @sam 2 @me 1.',
            parse_mode='HTML',reply_markup=ForceReply(selective=True))
        with db() as conn:
            conn.execute('INSERT INTO photo_prompts VALUES(%s,%s,%s) ON CONFLICT DO NOTHING',(chat,prompt.message_id,batch))
    else:
        await log(update,context,db,refresh,[('me',int(action))],{},batch)


def attribution(conn, chat, source, uploader, session):
    """Attribute to recorded people, then their session teams; fall back to uploader."""
    people=conn.execute('SELECT user_id,name FROM logs WHERE chat_id=%s AND message_id=%s ORDER BY user_id',
                        (chat,source)).fetchall()
    fallback=not people
    if fallback:
        row=conn.execute('SELECT name FROM diary_people WHERE chat_id=%s AND user_id=%s',(chat,uploader)).fetchone()
        people=[(uploader,row[0] if row else f'User {uploader}')]
    mode=conn.execute('SELECT mode,team_a,team_b FROM beer_sessions WHERE id=%s AND chat_id=%s',
                      (session,chat)).fetchone() if session else None
    groups={}
    prefix=f'session-{session}/' if session else ''
    for uid,name in people:
        team=conn.execute('SELECT team FROM beer_session_members WHERE session_id=%s AND user_id=%s',
                          (session,uid)).fetchone() if mode and mode[0]=='battle' else None
        if team:
            label=mode[team[0]+1]
            kind,identity='teams',str(team[0])
        else:
            label=name
            kind,identity=('uploaders' if fallback else 'people'),str(uid)
        slug=re.sub(r'[^A-Za-z0-9_-]+','-',label).strip('-')[:40] or kind
        folder=f'{prefix}{kind}/{slug}-{identity}'
        group=groups.setdefault(folder,dict(folder=folder,label=label,kind=kind,user_ids=[],basis='uploader' if fallback else 'recorded_people'))
        group['user_ids'].append(uid)
    return list(groups.values())


async def export(update, context, db, session=None):
    try:
        await _export(update, context, db, session)
    except (TelegramError, OSError):
        await update.effective_message.reply_text('The export was interrupted. Images are still saved; tap Download images to retry.')


async def _export(update, context, db, session=None):
    """Send bounded ZIP parts back to the originating chat; never accept a destination ID."""
    if update.callback_query:
        await update.callback_query.answer()
    chat=update.effective_chat.id
    msg=update.effective_message
    # A process-local lock prevents repeated taps from starting duplicate exports.
    lock=context.application.bot_data.setdefault(('image_export',chat),asyncio.Lock())
    if lock.locked():
        await msg.reply_text('An image export is already running in this chat.')
        return
    async with lock:
        with db() as conn:
            last=conn.execute('''SELECT max(i.id) FROM diary_images i JOIN photo_batches b ON b.id=i.batch_id
                WHERE i.chat_id=%s AND (%s::bigint IS NULL OR b.session_id=%s)''',(chat,session,session)).fetchone()[0]
        if last is None:
            await msg.reply_text('No saved images yet. I can export images received after photo archiving was enabled; resend older images to include them.')
            return
        await msg.reply_text('Preparing ZIP files with images and a JSON index. Larger exports arrive in numbered parts.')
        cursor=0
        part=1
        exported=0
        failed=0
        with tempfile.TemporaryDirectory(prefix='countbeer-export-') as directory:
            archive_path=Path(directory)/'images.zip'
            archive=zipfile.ZipFile(archive_path,'w',compression=zipfile.ZIP_STORED)
            manifest=[]
            async def send_part():
                nonlocal part, archive, manifest
                archive.writestr('index.json',json.dumps(manifest,ensure_ascii=False,indent=2))
                archive.close()
                with archive_path.open('rb') as handle:
                    await msg.reply_document(handle,filename=f"countbeer-{'session-'+str(session) if session else 'images'}-{part:03}.zip",caption=f'Images · part {part}',write_timeout=120)
                part+=1
                manifest=[]
                archive=zipfile.ZipFile(archive_path,'w',compression=zipfile.ZIP_STORED)
            try:
                while cursor<last:
                    with db() as conn:
                        rows=conn.execute('''SELECT i.id,i.message_id,i.file_id,i.extension,i.created_at,i.uploader_id,b.session_id,b.source_message
                            FROM diary_images i JOIN photo_batches b ON b.id=i.batch_id
                            WHERE i.chat_id=%s AND i.id>%s AND i.id<=%s AND (%s::bigint IS NULL OR b.session_id=%s)
                            ORDER BY i.id LIMIT 100''',(chat,cursor,last,session,session)).fetchall()
                    if not rows:
                        break
                    for iid,mid,fid,ext,created,uploader,sid,source in rows:
                        cursor=iid
                        item={'message_id':mid,'uploaded_by':uploader,'date':created.isoformat(),'session_id':sid,'count_source_message':source}
                        with db() as conn:
                            groups=attribution(conn,chat,source,uploader,sid)
                        item['attributions']=groups
                        try:
                            file=await context.bot.get_file(fid)
                            if file.file_size and file.file_size>DOWNLOAD_LIMIT:
                                raise ValueError('oversize')
                            payload=await file.download_as_bytearray()
                            if len(payload)>DOWNLOAD_LIMIT:
                                raise ValueError('oversize')
                        except (TelegramError,ValueError):
                            item['error']='Image unavailable or larger than the download limit; retrieve the original from Telegram.'
                            failed+=1
                            manifest.append(item)
                            if len(manifest)>=500:
                                await send_part()
                            continue
                        filename=f"{created.strftime('%Y%m%d-%H%M%S')}_{mid}{ext}"
                        for group in groups:
                            if archive.fp.tell()+len(payload)>EXPORT_LIMIT and manifest:
                                await send_part()
                            path=group['folder']+'/'+filename
                            archive.writestr(path,payload)
                            manifest.append(dict(item,filename=path,folder_attribution=group))
                            if len(manifest)>=500:
                                await send_part()
                        exported+=1
                if manifest:
                    await send_part()
            finally:
                archive.close()
        await msg.reply_text(f'Export complete: {exported} images; {failed} unavailable. Any unavailable images are listed in index.json.')
