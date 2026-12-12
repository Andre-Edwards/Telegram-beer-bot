import os
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import psycopg
import tips


@unittest.skipUnless(os.getenv('SESSION_TEST_DATABASE_URL'), 'Requires isolated PostgreSQL')
class Stars(unittest.IsolatedAsyncioTestCase):
    def db(self):
        return psycopg.connect(os.environ['SESSION_TEST_DATABASE_URL'], options='-c search_path=tips_test')

    async def asyncSetUp(self):
        with psycopg.connect(os.environ['SESSION_TEST_DATABASE_URL']) as conn:
            conn.execute('DROP SCHEMA IF EXISTS tips_test CASCADE; CREATE SCHEMA tips_test')
        with self.db() as conn:
            tips.init(conn)
        self.msg = NS(reply_text=AsyncMock(), successful_payment=None)
        self.update = NS(effective_chat=NS(id=10,type='private'),effective_user=NS(id=10),effective_message=self.msg)
        self.context = NS(bot=NS(send_invoice=AsyncMock(),refund_star_payment=AsyncMock()))
        await tips.invoice(self.update,self.context,self.db,50)
        self.invoice = self.context.bot.send_invoice.call_args.kwargs

    async def test_invoice_and_checkout_validation(self):
        self.assertEqual(self.invoice['currency'],'XTR')
        self.assertEqual(self.invoice['provider_token'],'')
        self.assertEqual(self.invoice['prices'][0].amount,50)
        for uid,currency,amount,expected in [(10,'XTR',50,True),(11,'XTR',50,False),(10,'USD',50,False),(10,'XTR',51,False)]:
            query=NS(invoice_payload=self.invoice['payload'],from_user=NS(id=uid),currency=currency,total_amount=amount,answer=AsyncMock())
            await tips.checkout(NS(pre_checkout_query=query),self.context,self.db)
            self.assertEqual(query.answer.call_args.kwargs['ok'],expected)
        with self.db() as conn:
            conn.execute("UPDATE tip_orders SET created_at=now()-interval '25 hours'")
        query.answer.reset_mock()
        query.total_amount=50
        await tips.checkout(NS(pre_checkout_query=query),self.context,self.db)
        self.assertFalse(query.answer.call_args.kwargs['ok'])

    async def test_durable_duplicate_receipt_and_refund_ownership(self):
        self.msg.successful_payment=NS(invoice_payload=self.invoice['payload'],currency='XTR',total_amount=50,telegram_payment_charge_id='charge-one')
        tips.save_payment(self.update,self.db) # webhook persists before ack
        await tips.paid(self.update,self.context,self.db)
        await tips.paid(self.update,self.context,self.db)
        self.msg.reply_text.assert_awaited_once()
        with self.db() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM tip_payments').fetchone()[0],1)
            self.assertIsNone(tips.valid_order(conn,self.invoice['payload'],10,'XTR',50))
        self.update.callback_query=NS(data='tip:refund:'+self.invoice['payload'][4:],answer=AsyncMock(),edit_message_text=AsyncMock())
        self.update.effective_user.id=11
        await tips.callback(self.update,self.context,self.db)
        self.context.bot.refund_star_payment.assert_not_awaited()
        self.update.effective_user.id=10
        await tips.callback(self.update,self.context,self.db)
        self.context.bot.refund_star_payment.assert_awaited_once_with(user_id=10,telegram_payment_charge_id='charge-one')
        with self.db() as conn:
            self.assertTrue(conn.execute('SELECT refunded FROM tip_payments').fetchone()[0])

    async def test_mismatched_receipt_not_saved(self):
        self.msg.successful_payment=NS(invoice_payload=self.invoice['payload'],currency='USD',total_amount=50,telegram_payment_charge_id='bad')
        await tips.paid(self.update,self.context,self.db)
        self.msg.reply_text.assert_not_awaited()
        with self.db() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM tip_payments').fetchone()[0],0)

    async def test_custom_prompt_validation_and_expiry(self):
        from message_cleanup import init
        with self.db() as conn:
            init(conn)
            conn.execute('INSERT INTO tip_prompts(chat_id,message_id,user_id) VALUES(10,5,10)')
        self.msg.reply_to_message=NS(message_id=5)
        self.msg.chat_id=10
        self.context.bot.send_invoice.reset_mock()
        for value in ('0','2501','1 beer','2.5'):
            self.msg.text=value
            self.assertTrue(await tips.reply(self.update,self.context,self.db))
        self.context.bot.send_invoice.assert_not_awaited()
        self.msg.text='125'
        await tips.reply(self.update,self.context,self.db)
        self.assertEqual(self.context.bot.send_invoice.call_args.kwargs['prices'][0].amount,125)
        with self.db() as conn:
            conn.execute("UPDATE tip_prompts SET created_at=now()-interval '2 hours'")
        self.context.bot.send_invoice.reset_mock()
        await tips.reply(self.update,self.context,self.db)
        self.context.bot.send_invoice.assert_not_awaited()
