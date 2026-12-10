# Rare Vanity Scanner

A bounded candidate monitor using an official bot token. A non-resolving invite is not proof that a vanity can be claimed. No automatic claiming, personal tokens, or rate-limit bypasses. Discord prohibits unauthorized mining/scraping; obtain permission for automated dictionary checking before enabling it. https://support-dev.discord.com/hc/en-us/articles/8563934450327-Discord-Developer-Policy

## Setup
1. Create or reuse a bot at https://discord.com/developers/applications. Install it to your server with the bot and applications.commands scopes and View Channel, Send Messages and Embed Links permissions in the alert channel. No privileged intents are needed.
2. Create a new Railway service from a private GitHub repository containing these files at its root. Do not commit your token or .env.
3. In Railway Variables, set TOKEN (bot token), BOT_OWNER_ID (your user ID), CHANNEL_ID (alert text channel ID), and optionally GUILD_ID (server ID for scoped commands). Enable Developer Mode in Discord to copy IDs.
4. Attach a Railway volume at /data and set DB_PATH=/data/vanities.db. Without a volume, history may be lost on redeploy. Use one replica only.
5. Start command: python main.py (also specified in railway.json). The first launch is paused. After permission and setup, use /scan to enable. Global commands may take time to appear; GUILD_ID enables server-local sync.

## Commands
/scan, /stop, /status, /stats, /available, /watch code, /unwatch code, /filter minimum maximum. Owner-only. /available lists up to 25 last-known non-resolving results with timestamps. /unwatch removes custom priority; built-in words remain.

## Defaults
3–8 letters, one candidate per minute, max 60 lookups in any rolling 24-hour window, at least 24h between checks of the same candidate, 20 custom-priority words. Unchecked candidates precede previously checked ones, then custom priority, oldest check and shorter names. The dictionary is curated locally and is not exhaustive. No repeat alert on an unchanged NOT FOUND status. A new NOT FOUND transition is eligible for an alert. A crash just after sending can cause a duplicate notification. HTTP lookup errors pause scanning; inspect logs before restarting. Scan state and history persist in SQLite. The filter only affects automatic dictionary entries; custom priorities bypass it. No availability or rarity is verified in advance.
