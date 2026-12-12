"""Telegram Stars support payments, separate from beer/session records."""
import logging
import re
import secrets
from telegram import InlineKeyboardButton as Button, InlineKeyboardMarkup as Markup, LabeledPrice, ForceReply
from telegram.error import TelegramError
import message_cleanup

LABEL = '🍺 Support the bot'
MAX_AMOUNT = 2500


def init(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS tip_orders (
        id TEXT PRIMARY KEY, user_id BIGINT NOT NULL,
        amount INTEGER NOT NULL CHECK(amount BETWEEN 1 AND 2500),
        created_at TIMESTAMPTZ NOT NULL DEFAULT now());
        CREATE TABLE IF NOT EXISTS tip_payments (
        charge_id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES tip_orders(id),
        user_id BIGINT NOT NULL, amount INTEGER NOT NULL,
        refunded BOOLEAN NOT NULL DEFAULT false,
        thanked BOOLEAN NOT NULL DEFAULT false,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now());
        CREATE TABLE IF NOT EXISTS tip_prompts (
        chat_id BIGINT NOT NULL, message_id BIGINT NOT NULL, user_id BIGINT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY(chat_id,message_id));''')


async def menu(update, context, db):
    if update.callback_query:
        await update.callback_query.answer()
    if update.effective_chat.type != 'private':
        await update.effective_message.reply_text('Support CountBeer in a private chat.', reply_markup=Markup([
            [Button(LABEL, url=f'https://t.me/{context.bot.username}?start=tip')]]))
        return
    await update.effective_message.reply_text(
        '🍺 COUNTBEER · Support the bot\n\nChoose a tip in Telegram Stars. '
        'Completely optional—no features or beer counts change.\n'
        'For payment help or a refund, use /paysupport.',
        reply_markup=Markup([[Button(f'⭐ {n}', callback_data=f'tip:amount:{n}') for n in (25, 50, 100)],
                            [Button('⭐ 250', callback_data='tip:amount:250'), Button('Custom amount', callback_data='tip:custom')]]))


async def invoice(update, context, db, amount):
    if not 1 <= amount <= MAX_AMOUNT or update.effective_chat.type != 'private':
        return
    order = secrets.token_hex(16)
    with db() as conn:
        conn.execute('INSERT INTO tip_orders(id,user_id,amount) VALUES(%s,%s,%s)',
                     (order, update.effective_user.id, amount))
    await context.bot.send_invoice(chat_id=update.effective_chat.id,
        title='Support CountBeer', description='An optional tip to support CountBeer. No features or beer counts change. Refunds: /paysupport.',
        payload=f'tip:{order}', provider_token='', currency='XTR',
        prices=[LabeledPrice('Optional tip', amount)], start_parameter='tip')


async def callback(update, context, db):
    query = update.callback_query
    if query.data == 'tip:menu':
        return await menu(update, context, db)
    await query.answer()
    if update.effective_chat.type != 'private':
        return await menu(update, context, db)
    if query.data == 'tip:custom':
        prompt = await update.effective_message.reply_text('How many Stars? Reply with 1–2500.',
            reply_markup=ForceReply(selective=True, input_field_placeholder='50'))
        with db() as conn:
            conn.execute('INSERT INTO tip_prompts(chat_id,message_id,user_id) VALUES(%s,%s,%s)',
                         (prompt.chat_id, prompt.message_id, update.effective_user.id))
    elif query.data.startswith('tip:amount:'):
        await invoice(update, context, db, int(query.data.rsplit(':', 1)[1]))
    elif query.data.startswith('tip:refund:'):
        order = query.data.rsplit(':', 1)[1]
        with db() as conn:
            payment = conn.execute('SELECT charge_id FROM tip_payments WHERE order_id=%s AND user_id=%s AND NOT refunded',
                                   (order, update.effective_user.id)).fetchone()
        if not payment:
            return await update.effective_message.reply_text('This tip is already refunded or unavailable.')
        try:
            await context.bot.refund_star_payment(user_id=update.effective_user.id, telegram_payment_charge_id=payment[0])
        except TelegramError as exc:
            if 'CHARGE_ALREADY_REFUNDED' not in str(exc).upper():
                await update.effective_message.reply_text('Telegram could not refund this payment right now. Please try /paysupport again.')
                return
        with db() as conn:
            conn.execute('UPDATE tip_payments SET refunded=true WHERE charge_id=%s', (payment[0],))
        await query.edit_message_text('✓ Your Stars tip has been refunded.')


async def reply(update, context, db):
    msg = update.effective_message
    if not msg.reply_to_message:
        return False
    with db() as conn:
        prompt = conn.execute('''SELECT user_id, created_at > now()-interval '1 hour'
            FROM tip_prompts WHERE chat_id=%s AND message_id=%s''',
            (msg.chat_id, msg.reply_to_message.message_id)).fetchone()
    if not prompt:
        return False
    if prompt[0] != update.effective_user.id or not prompt[1]:
        await msg.reply_text('That tip prompt has expired. Use /tip to start again.')
        return True
    if not re.fullmatch(r'[0-9]{1,4}', msg.text.strip()) or not 1 <= int(msg.text.strip()) <= MAX_AMOUNT:
        await msg.reply_text('Reply to the Stars prompt with a whole number from 1 to 2500.')
        return True
    await invoice(update, context, db, int(msg.text.strip()))
    with db() as conn:
        message_cleanup.schedule(conn, msg.chat_id, [msg.reply_to_message.message_id])
    return True


def valid_order(conn, payload, user_id, currency, amount):
    if currency != 'XTR' or not re.fullmatch(r'tip:[a-f0-9]{32}', payload):
        return None
    return conn.execute('''SELECT id FROM tip_orders WHERE id=%s AND user_id=%s AND amount=%s
        AND created_at > now()-interval '24 hours'
        AND NOT EXISTS (SELECT 1 FROM tip_payments WHERE order_id=tip_orders.id)''',
        (payload[4:], user_id, amount)).fetchone()


async def checkout(update, context, db):
    query = update.pre_checkout_query
    try:
        with db() as conn:
            valid = valid_order(conn, query.invoice_payload, query.from_user.id, query.currency, query.total_amount)
    except Exception:
        valid = False
        logging.getLogger(__name__).exception('Stars checkout validation failed')
    await query.answer(ok=bool(valid), **({} if valid else {'error_message': 'This tip invoice is unavailable. Please create a new one with /tip.'}))


def save_payment(update, db):
    payment = update.effective_message.successful_payment
    with db() as conn:
        # Receipt processing deliberately does not expire an already-paid order.
        order = conn.execute('SELECT id FROM tip_orders WHERE id=%s AND user_id=%s AND amount=%s',
            (payment.invoice_payload.removeprefix('tip:'), update.effective_user.id, payment.total_amount)).fetchone()
        if payment.currency != 'XTR' or not payment.invoice_payload.startswith('tip:') or not order:
            logging.getLogger(__name__).error('Unmatched Stars receipt; requires payment reconciliation')
            return
        conn.execute('''INSERT INTO tip_payments(charge_id,order_id,user_id,amount)
            VALUES(%s,%s,%s,%s) ON CONFLICT(charge_id) DO NOTHING''',
            (payment.telegram_payment_charge_id, order[0], update.effective_user.id, payment.total_amount))
    return order[0]


async def paid(update, context, db):
    payment = update.effective_message.successful_payment
    if not save_payment(update, db):
        return
    with db() as conn:
        thanked = conn.execute('SELECT thanked FROM tip_payments WHERE charge_id=%s',
                               (payment.telegram_payment_charge_id,)).fetchone()[0]
    if not thanked:
        await update.effective_message.reply_text(f'⭐ Thank you for supporting CountBeer with {payment.total_amount} Stars!')
        with db() as conn:
            conn.execute('UPDATE tip_payments SET thanked=true WHERE charge_id=%s', (payment.telegram_payment_charge_id,))


async def support(update, context, db):
    if update.effective_chat.type != 'private':
        return await menu(update, context, db)
    with db() as conn:
        rows = conn.execute('''SELECT order_id,amount,created_at FROM tip_payments
            WHERE user_id=%s AND NOT refunded ORDER BY created_at DESC LIMIT 10''',
            (update.effective_user.id,)).fetchall()
    await update.effective_message.reply_text(
        '⭐ Payment support\n\nTips are optional and do not unlock features. '
        'If a payment failed, check your Stars balance before trying again. '
        'To refund a completed tip, choose it below. Refunded tips return as Stars. '
        'Older tips appear as newer ones are refunded.' if rows else
        '⭐ Payment support\n\nNo unrefunded tips are recorded for you. If a payment is pending, check your Telegram Stars transaction history and try /paysupport again shortly.',
        reply_markup=Markup([[Button(f'Refund {amount} ⭐ · {date:%d %b %Y}', callback_data=f'tip:refund:{order}')]
                             for order, amount, date in rows] + [[Button('Back to tips', callback_data='tip:menu')]]))
