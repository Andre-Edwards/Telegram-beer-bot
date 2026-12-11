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

## Group sessions

Give the bot permission to pin messages, then create a session as a group administrator:

- `/session shared 20` — combined countdown to 20 recorded beers.
- `/session race 10` — first participant recorded at 10.
- `/session battle 30 Amber | Stout` — first team recorded at 30; team names are optional.

Participants tap **Join** (or a team) before an admin taps **Start**. Team selection is locked after starting. Only joined participants' new diary entries in that group count; existing records and private-chat entries are excluded. One open session is allowed per group. The pinned amber card updates on entries, undo, and admin removal. `/session` reopens and repins the latest card if necessary.

Reaching X displays a provisional result. An admin selects **Confirm result** and confirms ending the session. Admins can also end early or cancel a lobby. A result is based on entry order, not verified consumption time. Late corrections update the historical card and require fresh admin confirmation, without reopening counting. Session state survives restarts. Targets are records, not instructions to drink.

For database integration tests, set `SESSION_TEST_DATABASE_URL` to an **isolated UTF-8 PostgreSQL test database** and run the test command above. The suite recreates its `session_test` schema; never point it at production.
