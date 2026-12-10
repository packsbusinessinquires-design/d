import os
import re
import sqlite3
import time
import logging
from pathlib import Path
from datetime import datetime, timezone

import discord
from discord.ext import commands, tasks
from discord import app_commands
from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(level=logging.INFO)
log = logging.getLogger('vanity')
TOKEN = os.environ['TOKEN']
OWNER_ID = int(os.environ['BOT_OWNER_ID'])
CHANNEL_ID = int(os.environ['CHANNEL_ID'])
GUILD_ID = int(os.environ.get('GUILD_ID') or '0')
INTERVAL = 1
DAILY_LIMIT = 99999999
RECHECK = 24 * 3600
MAX_CUSTOM = 20
DB_PATH = Path(os.getenv('DB_PATH', 'data/vanities.db'))
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
db = sqlite3.connect(DB_PATH)
db.row_factory = sqlite3.Row

db.executescript('''
CREATE TABLE IF NOT EXISTS candidates (
 code TEXT PRIMARY KEY, custom INTEGER NOT NULL DEFAULT 0,
 status TEXT NOT NULL DEFAULT 'PENDING', checked_at INTEGER NOT NULL DEFAULT 0,
 alert INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS attempts (at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS attempts_at ON attempts(at);
''')

def setting(key, default):
    row = db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
    return row['value'] if row else default


def set_setting(key, value):
    with db:
        db.execute('INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, str(value)))


def valid(code):
    return bool(re.fullmatch(r'[a-z]{3,12}', code))


words = Path(__file__).with_name('words.txt').read_text().splitlines()
with db:
    for word in sorted(set(w.strip().lower() for w in words)):
        if valid(word):
            db.execute('INSERT OR IGNORE INTO candidates(code) VALUES (?)', (word,))


def enabled():
    return setting('enabled', '0') == '1'


def bounds():
    return int(setting('min', '3')), int(setting('max', '8'))


def today_count():
    return db.execute('SELECT COUNT(*) FROM attempts WHERE at > ?', (int(time.time())-86400,)).fetchone()[0]


class VanityBot(commands.Bot):
    async def setup_hook(self):
        if GUILD_ID:
            guild = discord.Object(id=GUILD_ID)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
        else:
            await self.tree.sync()
        scanner.start()


bot = VanityBot(command_prefix='!', intents=discord.Intents.default(), allowed_mentions=discord.AllowedMentions.none())


@bot.event
async def on_ready():
    log.info('Connected as %s; scanning %s', bot.user, enabled())


async def owner(interaction):
    if interaction.user.id != OWNER_ID:
        await interaction.response.send_message('Unauthorized.', ephemeral=True)
        return False
    if GUILD_ID and interaction.guild_id != GUILD_ID:
        await interaction.response.send_message('Use the configured server.', ephemeral=True)
        return False
    return True


async def deliver_alert():
    row = db.execute('SELECT code, checked_at FROM candidates WHERE alert=1 ORDER BY checked_at LIMIT 1').fetchone()
    if not row:
        return
    channel = bot.get_channel(CHANNEL_ID)
    if channel is None:
        channel = await bot.fetch_channel(CHANNEL_ID)
    if not isinstance(channel, (discord.TextChannel, discord.Thread)):
        raise ValueError('CHANNEL_ID must refer to a text channel or thread')
    if GUILD_ID and channel.guild.id != GUILD_ID:
        raise ValueError('Notification channel is outside GUILD_ID')
    code = row['code']
    embed = discord.Embed(title='Potential rare vanity', description=f'**discord.gg/{code}**\nInvite did not resolve. This does not prove it is claimable.', color=discord.Color.gold(), timestamp=datetime.fromtimestamp(row['checked_at'], timezone.utc))
    embed.add_field(name='Length', value=str(len(code)))
    embed.add_field(name='Next step', value='Verify manually in Server Settings.')
    await channel.send(embed=embed)
    with db:
        db.execute('UPDATE candidates SET alert=0 WHERE code=?', (code,))


@tasks.loop(seconds=INTERVAL)
async def scanner():
    if not enabled():
        return
    try:
        await deliver_alert()
    except (discord.HTTPException, ValueError):
        log.exception('Notification delivery failed; will retry')
        return
    now = int(time.time())
    if today_count() >= DAILY_LIMIT:
        return
    lo, hi = bounds()
    row = db.execute('''SELECT * FROM candidates
        WHERE (custom=1 OR length(code) BETWEEN ? AND ?) AND checked_at <= ?
        ORDER BY (checked_at=0) DESC, custom DESC, checked_at ASC, length(code) ASC, code ASC LIMIT 1''', (lo, hi, now-RECHECK)).fetchone()
    if not row:
        return
    code = row['code']
    with db:
        db.execute('DELETE FROM attempts WHERE at <= ?', (now-86400,))
        db.execute('INSERT INTO attempts VALUES (?)', (now,))
    try:
        await bot.fetch_invite(code, with_counts=False, with_expiration=False)
        status = 'RESOLVES'
    except discord.NotFound:
        status = 'NOT FOUND'
    except (discord.HTTPException, discord.RateLimited, OSError):
        log.exception('Lookup failed; scanner paused. Use /scan after investigating.')
        set_setting('enabled', '0')
        return
    # Re-read the row in case a command ran during the network request.
    with db:
        db.execute('''UPDATE candidates SET alert=CASE
            WHEN ?='NOT FOUND' AND status!='NOT FOUND' THEN 1
            WHEN ?='RESOLVES' THEN 0 ELSE alert END,
            status=?, checked_at=? WHERE code=?''', (status, status, status, int(time.time()), code))
    if enabled():
        try:
            await deliver_alert()
        except (discord.HTTPException, ValueError):
            log.exception('Notification delivery failed; will retry')


@scanner.before_loop
async def before_scanner():
    await bot.wait_until_ready()


@bot.tree.command(name='scan', description='Start the saved candidate scanner')
async def scan(interaction: discord.Interaction):
    if not await owner(interaction):
        return
    set_setting('enabled', '1')
    await interaction.response.send_message('Scanner enabled. One lookup per minute, at most 60 per rolling 24 hours.', ephemeral=True)


@bot.tree.command(name='stop', description='Pause future lookups')
async def stop(interaction: discord.Interaction):
    if not await owner(interaction):
        return
    set_setting('enabled', '0')
    await interaction.response.send_message('Scanner paused. An in-flight lookup may finish.', ephemeral=True)


@bot.tree.command(name='watch', description='Prioritize a specific word')
async def watch(interaction: discord.Interaction, code: str):
    if not await owner(interaction):
        return
    code = code.strip().lower()
    if not valid(code):
        await interaction.response.send_message('Enter a word of 3–12 ASCII letters.', ephemeral=True)
        return
    existing = db.execute('SELECT custom FROM candidates WHERE code=?', (code,)).fetchone()
    if not (existing and existing['custom']) and db.execute('SELECT COUNT(*) FROM candidates WHERE custom=1').fetchone()[0] >= MAX_CUSTOM:
        await interaction.response.send_message('Custom watchlist limit reached.', ephemeral=True)
        return
    with db:
        db.execute('INSERT INTO candidates(code,custom) VALUES (?,1) ON CONFLICT(code) DO UPDATE SET custom=1', (code,))
    await interaction.response.send_message(f'Prioritized: {code}', ephemeral=True)


@bot.tree.command(name='unwatch', description='Remove custom priority from a word')
async def unwatch(interaction: discord.Interaction, code: str):
    if not await owner(interaction):
        return
    code = code.strip().lower()
    with db:
        if code in {w.strip().lower() for w in words}:
            db.execute('UPDATE candidates SET custom=0 WHERE code=?', (code,))
        else:
            db.execute('DELETE FROM candidates WHERE code=? AND custom=1', (code,))
    await interaction.response.send_message(f'Custom priority removed: {code}. Built-in words remain in the dictionary.', ephemeral=True)


@bot.tree.command(name='filter', description='Set automatic dictionary word lengths')
async def filter_words(interaction: discord.Interaction, minimum: app_commands.Range[int, 3, 12], maximum: app_commands.Range[int, 3, 12]):
    if not await owner(interaction):
        return
    if minimum > maximum:
        await interaction.response.send_message('Minimum must not exceed maximum.', ephemeral=True)
        return
    set_setting('min', minimum)
    set_setting('max', maximum)
    await interaction.response.send_message(f'Dictionary filter: {minimum}–{maximum} letters. Custom words bypass this filter.', ephemeral=True)


@bot.tree.command(name='stats', description='Show saved lookup totals')
async def stats(interaction: discord.Interaction):
    if not await owner(interaction):
        return
    counts = {r['status']: r['n'] for r in db.execute('SELECT status, COUNT(*) AS n FROM candidates GROUP BY status')}
    await interaction.response.send_message(f"Dictionary and custom words: {sum(counts.values())}\nUnchecked: {counts.get('PENDING', 0)}\nResolving: {counts.get('RESOLVES', 0)}\nNot found: {counts.get('NOT FOUND', 0)}\nLookups in past 24h: {today_count()}/{DAILY_LIMIT}", ephemeral=True)


@bot.tree.command(name='available', description='List last-known non-resolving words (not guaranteed available)')
async def available(interaction: discord.Interaction):
    if not await owner(interaction):
        return
    rows = db.execute("SELECT code, checked_at FROM candidates WHERE status='NOT FOUND' ORDER BY length(code), code LIMIT 25").fetchall()
    lines = [f"`{r['code']}` — <t:{r['checked_at']}:R>" for r in rows]
    await interaction.response.send_message('Last known NOT FOUND (up to 25; manually verify):\n'+'\n'.join(lines) if lines else 'No non-resolving words recorded.', ephemeral=True)


@bot.tree.command(name='status', description='Show scanner configuration')
async def status(interaction: discord.Interaction):
    if not await owner(interaction):
        return
    lo, hi = bounds()
    await interaction.response.send_message(f"Scanner: {'running' if enabled() else 'paused'}\nDictionary length: {lo}–{hi}\nLookup interval: {INTERVAL}s\nDaily limit: {DAILY_LIMIT}\nRecheck: at least 24 hours\nAlert channel: <#{CHANNEL_ID}>", ephemeral=True)


bot.run(TOKEN)
