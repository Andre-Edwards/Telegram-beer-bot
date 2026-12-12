# CountBeer — Telegram Beer Diary

A Python Telegram bot with PostgreSQL persistence and duplicate-message protection.

## In-chat dashboard

`/start` opens an amber image card with native Telegram buttons. Overview shows your last 24 hours, seven UTC calendar days, all-time totals, and a daily chart. History, Trends, and Settings update the same message. Records are scoped to the current chat and user; only the owner can operate their dashboard buttons.

**Log beer** prompts for a message such as `1 beer` or `/beer 1`. **Undo** asks for confirmation before deleting the selected entry. **Refresh** reloads the current tab. Existing miniapp reply keyboards are replaced on `/start`; the dashboard does not need the miniapp. The legacy `/app` and `/api/diary` routes remain available for existing links.

Other commands: `/help`, `/stats`, `/undo`, `/groupstats`. Group administrators can use `/dashboard` to pin the group card, `/setscale 1000` to change its chart scale, and `/remove` in reply to an original log message to correct it. Photos use manual count prompts; no AI service or API key is needed.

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

In team battles, participants tap a team before an admin taps **Start**. Shared countdown and First to X include everyone automatically after an admin starts the session. Team selection is locked after starting. New diary entries in that group count (team battles require team membership); existing records and private-chat entries are excluded. One open session is allowed per group. The pinned amber card updates on entries, undo, and admin removal. `/session` opens the setup flow; if a session is already open, it offers a Reopen & pin button.

Reaching X displays a provisional result. An admin selects **Confirm result** and confirms ending the session. Admins can also end early or cancel a lobby. A result is based on entry order, not verified consumption time. Late corrections update the historical card and require fresh admin confirmation, without reopening counting. Session state survives restarts. Targets are records, not instructions to drink.

For database integration tests, set `SESSION_TEST_DATABASE_URL` to an **isolated UTF-8 PostgreSQL test database** and run the test command above. The suite recreates its `session_test` schema; never point it at production.

## Button-based setup

Tap **New session · admin** on the group dashboard, a completed-session card, or the group welcome shown by `/start`. `/session` without arguments also opens the wizard.

1. Choose Shared countdown, First to X, or Team battle.
2. Choose a target preset, or tap Custom amount and reply to the bot's prompt.
3. For Team battle, keep Amber / Stout or tap a name and reply with its replacement.
4. Review the settings and tap Create & pin lobby.

Back and Cancel are available throughout. Only the admin who opened a draft can edit it, and admin permissions are rechecked at each step. Drafts are scoped to the group and admin, survive bot restarts, and expire after one hour. Custom replies must answer the current prompt so normal chat and beer logging remain unaffected. Failed pinning offers a Retry pin button.

The database test suite also recreates a `setup_test` schema in the isolated test database.

## Photos, tagged counts, and compilation downloads

Send a photo, image file (JPEG/PNG/WebP), or album. The bot saves its Telegram file reference and asks how many beers to record. Tap a quantity for yourself, or **Other / tag people** and reply with:

- `2` — two for the person replying.
- `@sam 2 @me 1` — two for Sam and one for the person sending this reply.
- Telegram's clickable person mention followed by a number also works for members without usernames.

Tagged counts also work as photo captions or standalone group messages. Any group member may log for other current members; the receipt identifies who recorded the counts. For username lookup, each person must first interact with the bot **in that group** (for example, send `/start`). The bot verifies current membership and username before recording; an unknown tag prevents the entire batch from being saved.

One album receives one count prompt; its counts are recorded once, and all of its images are retained. **Keep image only** archives it without counts. Each person can `/undo` their own count; admins can `/remove` by replying to any photo in the album or its count reply. To replace removed counts, send a new tagged message. Corrections do not delete the archived images. Joined participants' counts also update their active session.

Tap **Download images** or use `/exportphotos` for all archived images in the current chat. A session card's download button exports images uploaded during that session. Exports arrive in numbered ZIP parts with chronological filenames and `index.json` metadata. They are sent back into the same chat. Exports run in the background while normal logging remains available.

Archiving starts when this feature is deployed; the bot cannot recover earlier chat history, so resend old images to include them. Files remain on Telegram, with durable references in PostgreSQL, and are downloaded on demand. Missing or oversized files are listed in the ZIP index rather than silently omitted. The bot exports the largest Telegram photo version it received; send an image as a file to preserve its original quality. The hosted Telegram Bot API currently limits downloads to 20 MB per file; ZIP parts stay below its 50 MB upload limit ([Telegram file limits](https://core.telegram.org/bots/api#sending-files)).

Startup migrates the diary key to `(chat_id, message_id, user_id)` and preserves existing session links. This allows multiple people in one entry. Recording receipts prevent replaying a completed photo or message from re-adding counts after undo. Integration tests also recreate an isolated `photo_test` schema.

## Repeat photo counts and organised exports

The photo prompt is now “How many? Reply with a number or @sam 2 @me 1.” Its **Use previous** button repeats the clicking member's most recent remaining photo counts in the same chat, before the current photo. It reuses the same people and quantities, rechecks membership, and records the new photo only once. Someone else's last entry is never reused. If no earlier photo counts exist, the bot asks for counts.

Download buttons remain on diaries and session dashboards, not on photo prompts. ZIPs organise images into session folders: **teams** for team battles, **people** for individual/versus sessions, and **uploaders** when no recorded people are available. If an uploader belongs to a battle team, the fallback uses that team. A photo attributed to several people or teams appears in each relevant folder; the JSON index includes the attribution and identifies uploader fallbacks. Undo/corrections are reflected at export time.

## Automatic message cleanup

Temporary bot text replies and confirmations disappear after about 10 seconds. Photo buttons remain until the photo is recorded or skipped, then their prompts disappear after 10 seconds. Completed team-name/target prompts are cleaned up too. Active menus, diary/session image cards, ZIP downloads, and users' photos and messages remain. Pending deletions are stored in PostgreSQL and resume after restarts; Telegram permission or connectivity limits can delay or prevent deletion. Cleanup tests use an isolated `cleanup_test` schema.

## Random rolls

`/roll 100` returns a random whole number from 0 through 100, inclusive. Supply any whole-number maximum from 0 to 999999999. Rolls identify the roller, do not change beer counts, and disappear after 10 seconds like other temporary bot replies.

## Open First-to-X sessions

Shared countdown and First to X include everyone in the group automatically. An admin can start an empty lobby without a Join step. Anyone who records beers (including a tagged recipient) appears in the standings; only entries recorded while the session is active count. Only team battle requires joining a team.

### Telegram Stars tips

`/tip` or **🍺 Support the bot** opens private tipping with 25, 50, 100, 250 Stars or a custom whole amount (1–2500). Tips are optional and never modify beer counts or unlock features. Group entry points link into the bot's private chat. Use `/start` to refresh an existing command menu.

Invoices use `XTR` and no payment-provider token. Checkout checks the payer, currency, amount, invoice age (24 hours), and previous payment. Charge IDs are persisted before webhook acknowledgement and deduplicated. `/paysupport` lists your latest unrefunded tips and provides self-service Stars refunds; only the original payer can request them. Invoices and interactive support menus remain visible; thank-you messages follow the 10-second cleanup setting.

**Owner payouts:** Open the bot's Stars balance as its owner (via @BotFather / your Telegram client's bot management), choose withdrawal through Fragment, complete any eligibility/identity verification, and connect your own TON wallet. Earned Stars generally become available after 21 days; the current interface requires at least 1,000 Stars. Fragment determines availability and withdrawal requirements. Rewards go to a TON wallet, not directly to a Cambodian bank or automatically as USDT. No wallet seed phrase, private key, or custody belongs in this bot. Verify Fragment access before relying on payouts. See https://core.telegram.org/api/stars and https://telegram.org/tos/bot-developers .

The automated tests use only mocked Telegram payment calls; no real Stars are charged or refunded. The isolated test database additionally recreates the `tips_test` schema.
