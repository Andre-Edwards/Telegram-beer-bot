# Telegram Beer Diary

A Python Telegram bot for recording personal beer consumption, with PostgreSQL persistence and duplicate-message protection. No AI API is needed for text logging.

## Setup
1. Create a bot using Telegram @BotFather.
2. Provision PostgreSQL.
3. Set TELEGRAM_BOT_TOKEN and DATABASE_URL as environment variables. Never commit credentials.
4. Install dependencies: pip install -r requirements.txt
5. Run: python bot.py

For Render, create a background worker linked to this repository, use the install command above and start command python bot.py. Add the two environment variables in the dashboard. Run only one polling instance. Hosting may incur charges.

Commands: /start, /beer 1, /stats, /undo. Text such as "1 beer" is also supported when Telegram delivers the message to the bot. In groups, BotFather privacy mode may need to be disabled for ordinary text; slash commands work without that change.

Statistics are scoped to each chat and Telegram user. The diary does not award prizes or encourage consumption targets. Photo recognition and administrator corrections are not implemented in this initial version.
