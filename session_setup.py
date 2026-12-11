"""Admin-only, persistent, chat-scoped session setup wizard."""
import secrets
import time
from telegram import InlineKeyboardButton as Button, InlineKeyboardMarkup, ForceReply
from telegram.error import BadRequest
from psycopg.types.json import Jsonb
import group_sessions
import message_cleanup


def init(conn):
    message_cleanup.init(conn)
    conn.execute('''CREATE TABLE IF NOT EXISTS beer_session_drafts (
        chat_id BIGINT NOT NULL, user_id BIGINT NOT NULL, data JSONB NOT NULL,
        PRIMARY KEY(chat_id,user_id))''')


def read(db, chat, user):
    with db() as conn:
        row = conn.execute('SELECT data FROM beer_session_drafts WHERE chat_id=%s AND user_id=%s', (chat,user)).fetchone()
    return row[0] if row else None


def save(db, chat, user, draft):
    with db() as conn:
        conn.execute('''INSERT INTO beer_session_drafts VALUES(%s,%s,%s)
            ON CONFLICT(chat_id,user_id) DO UPDATE SET data=EXCLUDED.data''', (chat,user,Jsonb(draft)))


def view(d):
    def b(label, action):
        return Button(label, callback_data=f"setup:{d['token']}:{action}")
    step = d['step']
    title = 'COUNTBEER · New session\n\n'
    if step == 'mode':
        title += '1 of 4 · Choose a mode'
        rows = [[b(label, mode)] for mode,label in group_sessions.MODES.items()]
    elif step in ('target','custom'):
        title += f"2 of 4 · {group_sessions.MODES[d['mode']]}\nChoose the recorded-beer target."
        rows = [[b(str(n), str(n)) for n in (5,10,20)], [b(str(n),str(n)) for n in (30,50,100)], [b('Custom amount','custom')]]
        if step == 'custom':
            title += '\nReply to the prompt with a whole number from 1 to 100000.'
    elif step in ('teams','name0','name1'):
        title += f"3 of 4 · Team names\n{d['teams'][0]} vs {d['teams'][1]}\nTap a team to rename it, or keep these names."
        rows = [[b('Rename '+d['teams'][0],'name0')], [b('Rename '+d['teams'][1],'name1')], [b('Continue','review')]]
    else:
        title += f"Review session\nMode: {group_sessions.MODES[d['mode']]}\nTarget: {d['target']}"
        if d['mode'] == 'battle':
            title += f"\nTeams: {d['teams'][0]} vs {d['teams'][1]}"
        title += ('\n\nEveryone in this group is included. Create the lobby, then tap Start.'
                  if d['mode']!='battle' else '\n\nCreate the lobby, let people join, then tap Start.')
        rows = [[b('Create & pin lobby','create')]]
    rows.append(([b('Back','back')] if step != 'mode' else []) + [b('Cancel','cancel')])
    return title, InlineKeyboardMarkup(rows)


async def render(bot, chat, d):
    text, markup = view(d)
    try:
        await bot.edit_message_text(chat_id=chat,message_id=d['message'],text=text,reply_markup=markup)
    except BadRequest as exc:
        if 'message is not modified' not in str(exc).lower():
            raise


async def begin(update, context, db, is_admin):
    q = update.callback_query
    if not await is_admin(update,context):
        if q:
            await q.answer('Group administrators only.',show_alert=True)
        else:
            await update.effective_message.reply_text('Group administrators only.')
        return
    chat, user = update.effective_chat.id, update.effective_user.id
    if q:
        await q.answer()
    with db() as conn:
        current = conn.execute("SELECT id FROM beer_sessions WHERE chat_id=%s AND status<>'ended'", (chat,)).fetchone()
    if current:
        await update.effective_message.reply_text('This group already has an open session. End it before creating another.',
            reply_markup=InlineKeyboardMarkup([[Button('Reopen & pin session',callback_data=f'setup:pin:{current[0]}')]]))
        return
    d = dict(token=secrets.token_hex(6),step='mode',teams=['Amber','Stout'],expires=time.time()+3600,prompts=[])
    text, markup = view(d)
    msg = await update.effective_message.reply_text(text,reply_markup=markup)
    d['message'] = msg.message_id
    save(db,chat,user,d)


async def callback(update, context, db, is_admin):
    q = update.callback_query
    if q.data == 'setup:new':
        return await begin(update,context,db,is_admin)
    if not await is_admin(update,context):
        await q.answer('Group administrators only.',show_alert=True)
        return
    chat, user = update.effective_chat.id, update.effective_user.id
    _, token, action = q.data.split(':')
    d = read(db,chat,user)
    if not d or d['token'] != token or time.time()>d['expires'] or d['step'] in ('done','cancelled'):
        await q.answer('This setup is expired or belongs to another admin. Tap New session.',show_alert=True)
        return
    await q.answer()
    step = d['step']
    old_prompt=d.get('prompt')
    if action == 'cancel':
        if old_prompt:
            with db() as conn:
                message_cleanup.schedule(conn,chat,[old_prompt])
        d['step']='cancelled'
        save(db,chat,user,d)
        await q.edit_message_text('Session setup cancelled.',reply_markup=InlineKeyboardMarkup([[Button('New session',callback_data='setup:new')]]))
        return
    if action == 'back':
        d.pop('prompt',None)
        d['step'] = {'target':'mode','custom':'target','teams':'target','name0':'teams','name1':'teams',
                     'review':'teams' if d.get('mode')=='battle' else 'target'}.get(step,'mode')
    elif step == 'mode' and action in group_sessions.MODES:
        d.update(mode=action,step='target')
    elif step in ('target','custom') and action in ('5','10','20','30','50','100'):
        d.pop('prompt',None)
        d.update(target=int(action),step='teams' if d['mode']=='battle' else 'review')
    elif (step in ('target','custom') and action=='custom') or (step in ('teams','name0','name1') and action in ('name0','name1')):
        d['step']=action
        prompt = 'a whole-number target (1–100000)' if action=='custom' else 'a team name (1–20 characters)'
        msg = await context.bot.send_message(chat_id=chat,
            text=f'<a href="tg://user?id={user}">Session admin</a>, reply with {prompt}.',parse_mode='HTML',
            reply_markup=ForceReply(selective=True))
        d['prompt']=msg.message_id
        d['prompts'].append(msg.message_id)
    elif step in ('teams','name0','name1') and action=='review':
        d.pop('prompt',None)
        d['step']='review'
    elif step=='review' and action=='create':
        with db() as conn:
            # The unique open-session index also handles two admins creating at once.
            row = conn.execute('''INSERT INTO beer_sessions(chat_id,mode,target,team_a,team_b)
                VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id''',
                (chat,d['mode'],d['target'],*d['teams'])).fetchone()
        d['step']='done'
        save(db,chat,user,d)
        if not row:
            await q.edit_message_text('Another session is already open. End it before creating a new one.')
            return
        await q.edit_message_text('Session created. Everyone is included; tap Start.' if d['mode']!='battle'
                                  else 'Session created. Join the lobby, then tap Start.')
        try:
            await group_sessions.refresh(chat,context.bot,db,row[0],pin=True)
        except BadRequest:
            await q.message.reply_text('The session is saved, but I could not pin it. Give me pin permission, then tap Retry.',
                reply_markup=InlineKeyboardMarkup([[Button('Retry pin',callback_data=f'setup:pin:{row[0]}')]]))
        return
    if old_prompt and old_prompt != d.get('prompt'):
        with db() as conn:
            message_cleanup.schedule(conn,chat,[old_prompt])
    save(db,chat,user,d)
    await render(context.bot,chat,d)


async def reply(update, context, db, is_admin):
    msg = update.effective_message
    if not msg.reply_to_message:
        return False
    chat,user = update.effective_chat.id,update.effective_user.id
    d=read(db,chat,user)
    if not d or msg.reply_to_message.message_id not in d['prompts']:
        return False
    if not await is_admin(update,context):
        await msg.reply_text('Only a current group admin can finish this setup.')
        return True
    if time.time()>d['expires'] or msg.reply_to_message.message_id != d.get('prompt'):
        await msg.reply_text('That setup prompt is no longer active. Use the current setup buttons.')
        return True
    value=msg.text.strip()
    step=d['step']
    error=None
    if step=='custom':
        if not value.isascii() or not value.isdigit() or not 1<=int(value)<=100000:
            error='Reply with a whole number from 1 to 100000.'
        else:
            d.update(target=int(value),step='teams' if d['mode']=='battle' else 'review')
    elif step in ('name0','name1'):
        index=int(step[-1])
        if not 1<=len(value)<=20 or any(ord(c)<32 for c in value) or value.casefold()==d['teams'][1-index].casefold():
            error='Use a different team name, 1–20 characters on one line.'
        else:
            d['teams'][index]=value
            d['step']='teams'
    if error:
        await msg.reply_text(error+' Reply to the original prompt to try again.')
        return True
    with db() as conn:
        message_cleanup.schedule(conn,chat,[d['prompt']])
    d.pop('prompt',None)
    save(db,chat,user,d)
    await render(context.bot,chat,d)
    return True


async def retry_pin(update, context, db, is_admin):
    if not await is_admin(update,context):
        await update.callback_query.answer('Group administrators only.',show_alert=True)
        return
    await update.callback_query.answer()
    try:
        await group_sessions.refresh(update.effective_chat.id,context.bot,db,int(update.callback_query.data.split(':')[-1]),pin=True)
    except BadRequest:
        await update.effective_message.reply_text('Still unable to pin. Check my group permissions, then retry.')
