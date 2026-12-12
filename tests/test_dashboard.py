import unittest
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from PIL import Image
import bot
from diary_dashboard import diary_card, TABS

DATA = {'today': 2, 'total': 18,
        'days': [(date(2026, 12, 5) + timedelta(days=i), n)
                 for i, n in enumerate([0, 1, 0, 4, 2, 0, 2])]}


def update(owner=42, action='overview', user=42):
    query = SimpleNamespace(data=f'diary:{owner}:{action}', answer=AsyncMock(),
                            edit_message_media=AsyncMock(), edit_message_caption=AsyncMock(),
                            message=SimpleNamespace(reply_text=AsyncMock()))
    return SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=user),
                           effective_chat=SimpleNamespace(id=-100, type='group'))


class Cards(unittest.TestCase):
    def test_tabs_render_for_empty_and_large_totals(self):
        for tab in TABS:
            for count in (0, 999999):
                data = dict(DATA, today=count, total=count,
                            days=[(d, count) for d, _ in DATA['days']])
                image = Image.open(diary_card(data, tab))
                self.assertEqual(image.size, (900, 900))
                self.assertEqual(image.format, 'PNG')

    def test_reply_menu_has_no_web_app(self):
        with patch.dict('os.environ', {'RENDER_EXTERNAL_URL': 'https://example.com'}):
            self.assertTrue(all(b.web_app is None for row in bot.menu().keyboard for b in row))

    def test_data_is_scoped_and_utc(self):
        connection = MagicMock()
        connection.execute.return_value.fetchone.return_value = (2, 18)
        connection.execute.return_value.fetchall.return_value = DATA['days']
        with patch.object(bot, 'db') as db:
            db.return_value.__enter__.return_value = connection
            self.assertEqual(bot.diary_data(-100, 42), DATA)
        calls = connection.execute.call_args_list
        self.assertEqual(calls[0].args, ("SET LOCAL TIME ZONE 'UTC'",))
        self.assertEqual(calls[1].args[1], (-100, 42))
        self.assertEqual(calls[2].args[1], (-100, 42))


class Buttons(unittest.IsolatedAsyncioTestCase):
    async def test_other_user_cannot_view_or_delete(self):
        for action in ('history', 'delete:12'):
            event = update(action=action, user=99)
            with patch.object(bot, 'db') as db, patch.object(bot, 'diary_data') as data:
                await bot.diary_callback(event, SimpleNamespace())
                db.assert_not_called()
                data.assert_not_called()
            self.assertTrue(event.callback_query.answer.call_args.kwargs['show_alert'])

    async def test_tabs_edit_same_message(self):
        for tab in TABS:
            event = update(action=tab)
            with patch.object(bot, 'diary_data', return_value=DATA):
                await bot.diary_callback(event, SimpleNamespace())
            event.callback_query.edit_message_media.assert_awaited_once()
            buttons = event.callback_query.edit_message_media.call_args.kwargs['reply_markup']
            self.assertEqual(buttons.inline_keyboard[1][2].callback_data, f'diary:42:{tab}')

    async def test_log_requests_user_message_without_writing(self):
        event = update(action='log')
        with patch.object(bot, 'db') as db:
            await bot.diary_callback(event, SimpleNamespace())
            db.assert_not_called()
        event.callback_query.message.reply_text.assert_awaited_once()

    async def test_undo_confirmation_targets_original_entry(self):
        event = update(action='undo')
        connection = MagicMock()
        connection.execute.return_value.fetchone.return_value = (123, 2)
        with patch.object(bot, 'db') as db:
            db.return_value.__enter__.return_value = connection
            await bot.diary_callback(event, SimpleNamespace())
        markup = event.callback_query.edit_message_caption.call_args.kwargs['reply_markup']
        self.assertEqual(markup.inline_keyboard[0][0].callback_data, 'diary:42:delete:123')
        for removed in (1, 0):
            event.callback_query.data = 'diary:42:delete:123'
            connection.execute.return_value.rowcount = removed
            with patch.object(bot, 'db') as db, patch.object(bot, 'show_diary', new_callable=AsyncMock), patch.object(bot, 'safe_refresh', new_callable=AsyncMock):
                db.return_value.__enter__.return_value = connection
                await bot.diary_callback(event, SimpleNamespace(bot=None))
            self.assertEqual(connection.execute.call_args.args[1], (-100, 42, 123))

    async def test_start_replaces_old_keyboard_and_sends_card(self):
        event = update()
        event.callback_query = None
        event.effective_chat.type = 'private'
        event.effective_message = SimpleNamespace(reply_text=AsyncMock(), reply_photo=AsyncMock())
        with patch.object(bot, 'diary_data', return_value=DATA), patch.object(bot.command_menu, 'refresh_for_chat', new_callable=AsyncMock):
            await bot.start(event, SimpleNamespace(args=[]))
        event.effective_message.reply_text.assert_awaited_once()
        event.effective_message.reply_photo.assert_awaited_once()


if __name__ == '__main__':
    unittest.main()
