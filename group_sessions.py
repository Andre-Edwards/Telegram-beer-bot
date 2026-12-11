"""Persistent group sessions; diary entries remain the single source of truth."""
import logging
from telegram import InlineKeyboardButton as Button, InlineKeyboardMarkup, InputMediaPhoto
from telegram.error import BadRequest
from session_card import session_card

MODES = {'shared': 'Shared countdown', 'race': 'First to X', 'battle': 'Team battle'}
logger = logging.getLogger(__name__)


def init(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS beer_sessions (
        id BIGSERIAL PRIMARY KEY, chat_id BIGINT NOT NULL,
        mode TEXT NOT NULL CHECK(mode IN ('shared','race','battle')),
        target INTEGER NOT NULL CHECK(target BETWEEN 1 AND 100000),
        status TEXT NOT NULL DEFAULT 'lobby' CHECK(status IN ('lobby','active','ended')),
        team_a TEXT NOT NULL DEFAULT 'Amber', team_b TEXT NOT NULL DEFAULT 'Stout',
        pinned_id BIGINT, started_at TIMESTAMPTZ, ended_at TIMESTAMPTZ);
        ALTER TABLE beer_sessions ADD COLUMN IF NOT EXISTS result_confirmed BOOLEAN NOT NULL DEFAULT false;
        CREATE UNIQUE INDEX IF NOT EXISTS one_open_beer_session
        ON beer_sessions(chat_id) WHERE status <> 'ended';
        CREATE TABLE IF NOT EXISTS beer_session_members (
        session_id BIGINT REFERENCES beer_sessions(id), user_id BIGINT NOT NULL,
        name TEXT NOT NULL, team INTEGER NOT NULL CHECK(team IN (0,1)),
        PRIMARY KEY(session_id,user_id));
        CREATE TABLE IF NOT EXISTS beer_session_entries (
        id BIGSERIAL PRIMARY KEY, session_id BIGINT NOT NULL REFERENCES beer_sessions(id),
        chat_id BIGINT NOT NULL, message_id BIGINT NOT NULL,
        UNIQUE(chat_id,message_id),
        FOREIGN KEY(chat_id,message_id) REFERENCES logs(chat_id,message_id) ON DELETE CASCADE)""")

    # Upgrade existing single-person entries without losing diary/session history.
    conn.execute("""ALTER TABLE logs ADD COLUMN IF NOT EXISTS recorded_by BIGINT;
        UPDATE logs SET recorded_by=user_id WHERE recorded_by IS NULL;
        ALTER TABLE beer_session_entries ADD COLUMN IF NOT EXISTS user_id BIGINT;
        UPDATE beer_session_entries e SET user_id=l.user_id FROM logs l
        WHERE e.chat_id=l.chat_id AND e.message_id=l.message_id AND e.user_id IS NULL;
        ALTER TABLE beer_session_entries ALTER COLUMN user_id SET NOT NULL;
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='logs'::regclass
              AND contype='p' AND pg_get_constraintdef(oid)='PRIMARY KEY (chat_id, message_id)') THEN
            ALTER TABLE beer_session_entries DROP CONSTRAINT beer_session_entries_chat_id_message_id_fkey;
            ALTER TABLE beer_session_entries DROP CONSTRAINT beer_session_entries_chat_id_message_id_key;
            ALTER TABLE logs DROP CONSTRAINT logs_pkey;
            ALTER TABLE logs ADD PRIMARY KEY(chat_id,message_id,user_id);
            ALTER TABLE beer_session_entries ADD UNIQUE(chat_id,message_id,user_id);
            ALTER TABLE beer_session_entries ADD FOREIGN KEY(chat_id,message_id,user_id)
                REFERENCES logs(chat_id,message_id,user_id) ON DELETE CASCADE;
          END IF;
        END $$;""")


def attach_entry(conn, chat_id, message_id, user_id):
    # First-to-X is open: register each recorder (including tagged recipients) on entry.
    conn.execute("""INSERT INTO beer_session_members(session_id,user_id,name,team)
        SELECT s.id,l.user_id,l.name,0 FROM beer_sessions s JOIN logs l ON l.chat_id=s.chat_id
        WHERE s.chat_id=%s AND s.status='active' AND s.mode='race'
        AND l.message_id=%s AND l.user_id=%s
        ON CONFLICT(session_id,user_id) DO UPDATE SET name=EXCLUDED.name""",
        (chat_id,message_id,user_id))
    # Called in the same transaction as the original diary INSERT.
    conn.execute("""INSERT INTO beer_session_entries(session_id,chat_id,message_id,user_id)
        SELECT s.id,%s,%s,%s FROM beer_sessions s JOIN beer_session_members m ON m.session_id=s.id
        WHERE s.chat_id=%s AND s.status='active' AND m.user_id=%s
        ON CONFLICT DO NOTHING""", (chat_id, message_id, user_id, chat_id, user_id))


def affected_sessions(conn, chat_id, user_id=None, message_id=None):
    """Find dashboards before deleting their entry links via ON DELETE CASCADE."""
    ids = [r[0] for r in conn.execute("""SELECT DISTINCT e.session_id
        FROM beer_session_entries e JOIN logs l USING(chat_id,message_id,user_id)
        WHERE l.chat_id=%s AND (%s::bigint IS NULL OR l.user_id=%s)
        AND l.message_id=COALESCE(%s::bigint, (SELECT message_id FROM logs
            WHERE chat_id=%s AND user_id=%s ORDER BY created_at DESC,message_id DESC LIMIT 1))""",
        (chat_id, user_id, user_id, message_id, chat_id, user_id)).fetchall()]
    if ids:
        conn.execute("UPDATE beer_sessions SET result_confirmed=false WHERE id=ANY(%s)", (ids,))
    return ids


def load(conn, chat_id, session_id=None):
    row = conn.execute("""SELECT id,mode,target,status,team_a,team_b,pinned_id,result_confirmed
        FROM beer_sessions WHERE chat_id=%s AND (%s::bigint IS NULL OR id=%s)
        ORDER BY id DESC LIMIT 1""", (chat_id, session_id, session_id)).fetchone()
    if not row:
        return None
    session = dict(zip(('id','mode','target','status','team_a','team_b','pinned_id','result_confirmed'), row))
    members = conn.execute('SELECT user_id,name,team FROM beer_session_members WHERE session_id=%s ORDER BY user_id', (session['id'],)).fetchall()
    entries = conn.execute("""SELECT l.user_id,l.quantity FROM beer_session_entries e
        JOIN logs l USING(chat_id,message_id,user_id) WHERE e.session_id=%s ORDER BY e.id""", (session['id'],)).fetchall()
    session.update(calculate(session, members, entries))
    return session


def calculate(session, members, entries):
    names = {uid: name for uid, name, team in members}
    teams = {uid: team for uid, name, team in members}
    totals = {uid: 0 for uid in names}
    team_totals = [0, 0]
    total, winner = 0, None
    for uid, quantity in entries:
        totals[uid] += quantity
        team_totals[teams[uid]] += quantity
        total += quantity
        key, count = ('Everyone', total) if session['mode'] == 'shared' else (
            (names[uid], totals[uid]) if session['mode'] == 'race' else
            ((session['team_a'], session['team_b'])[teams[uid]], team_totals[teams[uid]]))
        if winner is None and count >= session['target']:
            winner = key
    if session['mode'] == 'battle':
        rows = list(zip((session['team_a'], session['team_b']), team_totals))
    else:
        rows = sorted(((names[uid], n) for uid, n in totals.items()), key=lambda x: -x[1])
    return {'total': total, 'winner': winner, 'rows': rows, 'members': len(members),
            'team_sizes': [sum(t == i for t in teams.values()) for i in (0, 1)]}


def keyboard(s):
    def button(label, action):
        return Button(label, callback_data=f"session:{s['id']}:{action}")
    rows = []
    if s['status'] == 'lobby':
        if s['mode'] != 'race':
            rows.append([button('Join ' + s['team_a'], 'join0'), button('Join ' + s['team_b'], 'join1')]
                        if s['mode'] == 'battle' else [button('Join session', 'join0')])
        rows.append([button('Start · admin', 'start'), button('Cancel session · admin', 'end')])
    elif s['status'] == 'active':
        rows.append([button('Confirm result · admin' if s['winner'] else 'End session · admin', 'end')])
    elif not s['result_confirmed']:
        rows.append([button('Confirm corrected result · admin', 'end')])
    if s['status'] == 'ended':
        rows.append([Button('New session · admin', callback_data='setup:new')])
    rows.append([button('Refresh', 'refresh'), Button('Download images', callback_data=f"images:{s['id']}")])
    return InlineKeyboardMarkup(rows)


async def refresh(chat_id, bot, db, session_id=None, pin=False):
    with db() as conn:
        s = load(conn, chat_id, session_id)
    if not s:
        return
    result = (f"Result: {s['winner']}" if s['status'] == 'ended' and s['result_confirmed'] else f"Awaiting admin confirmation: {s['winner']}") if s['winner'] else 'No target reached.'
    caption = (f"COUNTBEER · {MODES[s['mode']]} · {s['status'].title()}\n"
               f"Target: {s['target']} · Recorded: {s['total']} · Participants: {s['members']}\n"
               + (('Everyone in this group is included. Admin: tap Start.' if s['mode']=='race' else 'Join before the admin starts. Only new entries in this group count.') if s['status'] == 'lobby'
                  else result + '\nFirst means first recorded. Corrections update results.')
               + '\nLog actual consumption with /beer 1 or “1 beer”.')
    media = session_card(s)
    if s['pinned_id']:
        try:
            await bot.edit_message_media(chat_id=chat_id, message_id=s['pinned_id'],
                                         media=InputMediaPhoto(media, caption=caption), reply_markup=keyboard(s))
            if pin:
                await bot.pin_chat_message(chat_id, s['pinned_id'], disable_notification=True)
            return
        except BadRequest as exc:
            if 'message is not modified' in str(exc).lower():
                if pin:
                    await bot.pin_chat_message(chat_id, s['pinned_id'], disable_notification=True)
                return
            if not pin:
                raise
    msg = await bot.send_photo(chat_id, media, caption=caption, reply_markup=keyboard(s))
    with db() as conn:
        conn.execute('UPDATE beer_sessions SET pinned_id=%s WHERE id=%s', (msg.message_id, s['id']))
    await bot.pin_chat_message(chat_id, msg.message_id, disable_notification=True)


async def command(update, context, db, is_admin):
    if not await is_admin(update, context):
        await update.effective_message.reply_text('Group administrators only.')
        return
    args = context.args
    cid = update.effective_chat.id
    if not args:
        with db() as conn:
            existing = load(conn, cid)
        if existing:
            await refresh(cid, context.bot, db, pin=True)
            return
    if len(args) < 2 or args[0] not in MODES or not args[1].isdigit() or not 1 <= int(args[1]) <= 100000:
        await update.effective_message.reply_text(
            'Create a session:\n/session shared 20\n/session race 10\n/session battle 30\n'
            'Optional team names: /session battle 30 Amber | Stout\n'
            'X is a recording target, not a drinking instruction. Join before Start.')
        return
    teams = ['Amber', 'Stout']
    if len(args) > 2:
        teams = [s.strip() for s in ' '.join(args[2:]).split('|')]
        if args[0] != 'battle' or len(teams) != 2 or any(not t or len(t) > 20 for t in teams) or teams[0].casefold() == teams[1].casefold():
            await update.effective_message.reply_text('Use two different team names, up to 20 characters each, separated by |.')
            return
    with db() as conn:
        row = conn.execute("""INSERT INTO beer_sessions(chat_id,mode,target,team_a,team_b)
            VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id""",
            (cid, args[0], int(args[1]), *teams)).fetchone()
    if not row:
        await update.effective_message.reply_text('This group already has an open session. End it before creating another.')
        return
    await refresh(cid, context.bot, db, row[0], pin=True)


async def callback(update, context, db, is_admin):
    q = update.callback_query
    _, sid, action = q.data.split(':')
    cid, uid = update.effective_chat.id, update.effective_user.id
    if action not in ('join0', 'join1', 'refresh') and not await is_admin(update, context):
        await q.answer('Group administrators only.', show_alert=True)
        return
    await q.answer()
    with db() as conn:
        # Lock the session to serialize membership and lifecycle transitions.
        found = conn.execute('SELECT id FROM beer_sessions WHERE id=%s AND chat_id=%s FOR UPDATE', (int(sid), cid)).fetchone()
        if not found:
            return
        s = load(conn, cid, int(sid))
        if action.startswith('join') and s['status'] == 'lobby':
            team = int(action[-1]) if s['mode'] == 'battle' else 0
            conn.execute("""INSERT INTO beer_session_members(session_id,user_id,name,team) VALUES(%s,%s,%s,%s)
                ON CONFLICT(session_id,user_id) DO UPDATE SET name=EXCLUDED.name,team=EXCLUDED.team""",
                (s['id'], uid, update.effective_user.full_name, team))
        elif action == 'start' and s['status'] == 'lobby':
            if s['mode'] != 'race' and (not s['members'] or (s['mode'] == 'battle' and not all(s['team_sizes']))):
                await q.message.reply_text('Join first. Team battle needs at least one participant on each team.')
                return
            conn.execute("UPDATE beer_sessions SET status='active',started_at=now() WHERE id=%s", (s['id'],))
        elif action == 'end' and (s['status'] != 'ended' or not s['result_confirmed']):
            await q.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup([[
                Button('Confirm end · admin', callback_data=f'session:{sid}:confirm'),
                Button('Keep session', callback_data=f'session:{sid}:refresh')]]))
            return
        elif action == 'confirm':
            conn.execute("UPDATE beer_sessions SET status='ended',ended_at=COALESCE(ended_at,now()),result_confirmed=true WHERE id=%s", (s['id'],))
    await refresh(cid, context.bot, db, int(sid))
