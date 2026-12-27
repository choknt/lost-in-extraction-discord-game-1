import json
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import discord
from discord import app_commands
from supabase import create_client
from .config import Settings
from .game import GameService, RARITY_NAMES, RARITY_COLORS, KEY_PRICES, KEY_LABELS

logging.basicConfig(level=logging.INFO)
settings = Settings.from_env()
db = create_client(settings.supabase_url, settings.supabase_key)
game = GameService(db, settings.cloudinary_url, settings.drop_every_messages)
intents = discord.Intents.default()
intents.message_content = True
intents.messages = True
bot = discord.Client(intents=intents)
tree = app_commands.CommandTree(bot)

async def profile_for(interaction: discord.Interaction, user: discord.Member | discord.User | None = None):
    target = user or interaction.user
    avatar = str(target.display_avatar.url) if target.display_avatar else None
    return game.ensure_profile(str(interaction.guild_id), str(target.id), target.display_name, avatar)

@bot.event
async def on_ready():
    if settings.discord_guild_id:
        guild = discord.Object(id=settings.discord_guild_id)
        tree.copy_global_to(guild=guild)
        await tree.sync(guild=guild)
    else:
        await tree.sync()
    logging.info('Logged in as %s', bot.user)

@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return
    profile = game.ensure_profile(str(message.guild.id), str(message.author.id), message.author.display_name, str(message.author.display_avatar.url))
    count, reached = game.count_message(profile['id'])
    if reached:
        part = game.choose_part()
        quantity = game.grant_part(profile, part)
        weapon = part['weapons']
        embed = discord.Embed(title='Weapon Part Drop!', description=f'**{weapon["name"]} — {part["name"]}**\nYou now have: {quantity}\nReceived after {settings.drop_every_messages} messages', color=RARITY_COLORS.get(part['rarity'], 0x5865F2))
        embed.add_field(name='Rarity', value=RARITY_NAMES.get(part['rarity'], 'Unknown'))
        embed.set_thumbnail(url=weapon['image_url'])
        embed.set_footer(text='Lost In Extraction Discord Game 1')
        await message.channel.send(embed=embed)

@tree.command(name='profile', description='View a profile and collection progress')
@app_commands.describe(user='The player to view')
async def profile(interaction: discord.Interaction, user: discord.Member | None = None):
    if not interaction.guild: return await interaction.response.send_message('This command can only be used in a server.', ephemeral=True)
    p = await profile_for(interaction, user); stats = game.profile_stats(p)
    e = discord.Embed(title=f'Profile {p["display_name"]}', color=0x5865F2)
    if p.get('avatar_url'):
        e.set_thumbnail(url=p['avatar_url'])
    e.add_field(name='Credits', value=f'{p["credits"]:,}', inline=True)
    e.add_field(name='Level / XP', value=f'{1 + p["experience"] // 100} / {p["experience"]:,}', inline=True)
    e.add_field(name='Messages', value=f'{p["message_count"]:,} ({p["message_count"] % settings.drop_every_messages}/{settings.drop_every_messages})', inline=True)
    e.add_field(name='Parts', value=f'{stats["unique_parts"]} unique / {stats["total_parts"]} total', inline=True)
    e.add_field(name='Weapons with progress', value=f'{stats["weapons_with_parts"]}/{stats["total_weapons"]}', inline=True)
    e.add_field(name='Keys', value=f'Green {stats["keys"]["green"]} · Purple {stats["keys"]["purple"]} · Orange {stats["keys"]["orange"]}', inline=False)
    await interaction.response.send_message(embed=e)

@tree.command(name='inventory', description='View collected weapon parts')
async def inventory(interaction: discord.Interaction):
    p = await profile_for(interaction); rows = game.inventory(p['id'])
    if not rows: return await interaction.response.send_message(f'Your inventory is empty. Send {settings.drop_every_messages} messages to receive your first drop.')
    lines = [f'• {r["weapon_parts"]["weapons"]["name"]} — {r["weapon_parts"]["name"]} ×{r["quantity"]} ({RARITY_NAMES.get(r["weapon_parts"]["rarity"], "-")})' for r in rows[:25]]
    await interaction.response.send_message(embed=discord.Embed(title='Part Inventory', description='\n'.join(lines), color=0x22C55E))

@tree.command(name='shop', description='View the key shop and prices')
async def shop(interaction: discord.Interaction):
    lines = [f'**{KEY_LABELS[c]}** — {KEY_PRICES[c]:,} Credits' for c in KEY_PRICES]
    await interaction.response.send_message(embed=discord.Embed(title='Shop', description='\n'.join(lines) + '\n\nUse `/buy color quantity` to purchase keys.', color=0xF59E0B))

@tree.command(name='buy', description='Buy keys from the shop')
@app_commands.describe(color='green, purple, or orange', quantity='quantity')
async def buy(interaction: discord.Interaction, color: str, quantity: app_commands.Range[int, 1, 10] = 1):
    p = await profile_for(interaction)
    try: total = game.buy_key(p, color.lower(), quantity)
    except ValueError as ex: return await interaction.response.send_message(str(ex), ephemeral=True)
    await interaction.response.send_message(f'Bought {KEY_LABELS[color.lower()]} ×{quantity} successfully. Spent {total:,} Credits')

@tree.command(name='open-key', description='Use a key to open a random part box')
@app_commands.describe(color='green, purple, or orange')
async def open_key(interaction: discord.Interaction, color: str):
    p = await profile_for(interaction)
    try:
        part, quantity = game.open_key(p, color.lower())
    except ValueError as ex:
        return await interaction.response.send_message(str(ex), ephemeral=True)
    weapon = part['weapons']
    e = discord.Embed(title='Key Opened!', description=f'**{weapon["name"]} — {part["name"]}**\nYou now have {quantity} of this part', color=RARITY_COLORS.get(part['rarity'], 0x5865F2))
    e.add_field(name='Rarity', value=RARITY_NAMES.get(part['rarity'], 'Unknown'))
    e.set_thumbnail(url=weapon['image_url'])
    await interaction.response.send_message(embed=e)

async def part_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    if not interaction.guild:
        return []
    profile = game.ensure_profile(
        str(interaction.guild.id),
        str(interaction.user.id),
        interaction.user.display_name,
        str(interaction.user.display_avatar.url),
    )
    rows = game.inventory(profile['id'])
    current_lower = current.lower().strip()
    choices = []
    for row in rows:
        part = row.get('weapon_parts') or {}
        weapon = part.get('weapons') or {}
        label = f'{weapon.get("name", "Unknown")} — {part.get("name", "Unknown")} ×{row["quantity"]}'
        if row['quantity'] > 0 and (not current_lower or current_lower in label.lower()):
            choices.append(app_commands.Choice(name=label[:100], value=part['id']))
    return choices[:25]


@tree.command(name='sell', description='Sell a collected weapon part')
@app_commands.describe(part_id='Choose a collected part', quantity='quantity')
@app_commands.autocomplete(part_id=part_autocomplete)
async def sell(interaction: discord.Interaction, part_id: str, quantity: app_commands.Range[int, 1, 100] = 1):
    p = await profile_for(interaction)
    try: value, name = game.sell(p, part_id, quantity)
    except ValueError as ex: return await interaction.response.send_message(str(ex), ephemeral=True)
    await interaction.response.send_message(f'Sold {name} ×{quantity} and received {value:,} Credits')

class HealthHandler(BaseHTTPRequestHandler):
    def _send_health_headers(self, body: bytes):
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()

    def do_GET(self):
        if self.path not in ('/', '/health'):
            self.send_error(404)
            return
        body = json.dumps({'status': 'ok', 'service': 'lost-in-extraction-discord-game-1'}).encode()
        self._send_health_headers(body)
        self.wfile.write(body)

    def do_HEAD(self):
        if self.path not in ('/', '/health'):
            self.send_error(404)
            return
        body = json.dumps({'status': 'ok', 'service': 'lost-in-extraction-discord-game-1'}).encode()
        self._send_health_headers(body)

    def log_message(self, format, *args):
        logging.info('Health request: %s', format % args)


def start_health_server():
    port = int(os.getenv('PORT', '8080'))
    server = ThreadingHTTPServer(('0.0.0.0', port), HealthHandler)
    thread = threading.Thread(target=server.serve_forever, name='health-server', daemon=True)
    thread.start()
    logging.info('Health server listening on port %s', port)
    return server


def run():
    start_health_server()
    bot.run(settings.discord_token)
