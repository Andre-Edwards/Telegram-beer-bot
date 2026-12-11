# CountBeer — Telegram Beer Diary

A Python Telegram bot with PostgreSQL persistence and duplicate-message protection.

## In-chat dashboard

`/start` opens an amber image card with native Telegram buttons. Overview shows your last 24 hours, seven UTC calendar days, all-time totals, and a daily chart. History, Trends, and Settings update the same message. Records are scoped to the current chat and user; only the owner can operate their dashboard buttons.

**Log beer** prompts for a message such as `1 beer` or `/beer 1`. **Undo** asks for confirmation before deleting the selected entry. **Refresh** reloads the current tab. Existing miniapp reply keyboards are replaced on `/start`; the dashboard does not need the miniapp. The legacy `/app` and `/api/diary` routes remain available for existing links.

Other commands: `/help`, `/stats`, `/undo`, `/groupstats`. Group administrators can use `/dashboard` to pin the group card, `/setscale 1000` to change its chart scale, and `/remove` in reply to an original log message to correct it. Photo estimates are available by sending a photo captioned `/scan`, when `OPENAI_API_KEY` is configured. Estimates do not automatically create entries.

## Setup

1. Create a bot with Telegram @BotFather and provision PostgreSQL.
2. Set `TELEGRAM_BOT_TOKEN` and `DATABASE_URL`. Never commit credentials.
3. Install dependencies: `pip install -r requirements.txt`.
4. Run `python bot.py` for local polling. Run only one polling instance.

The included `render.yaml` configures a web service and PostgreSQL. With `RENDER_EXTERNAL_URL` and `WEBHOOK_SECRET` set, the bot uses webhooks and accepts both messages and button callbacks. In groups, BotFather privacy mode may need to be disabled for ordinary text; slash commands work without that change.

## Tests

Run `python -m unittest discover -s tests -v`. Tests render cards and check button ownership, navigation, undo targeting, and query scoping using mocks; no live Telegram or database credentials are needed.
