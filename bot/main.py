import json
import logging
import os
import threading
import time
from collections import defaultdict, deque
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
message_activity: dict[tuple[int, int], deque[float]] = defaultdict(deque)


def is_game_admin(interaction: discord.Interaction) -> bool:
    return interaction.user.id == settings.discord_admin_user_id


def v2_view(content: str, *, color: int = 0x5865F2, image_url: str | None = None) -> discord.ui.LayoutView:
    """Build a Discord Components V2 message view."""
    view = discord.ui.LayoutView(timeout=None)
    children: list[discord.ui.Item] = [discord.ui.TextDisplay(content)]
    if image_url:
        children.extend([
            discord.ui.Separator(),
            discord.ui.Section(
                discord.ui.TextDisplay('Artwork from the Lost In Extraction collection.'),
                accessory=discord.ui.Thumbnail(image_url),
            ),
        ])
    view.add_item(discord.ui.Container(*children, accent_color=color))
    return view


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
async def on_app_command_error(interaction: discord.Interaction, error: Exception):
    command_name = interaction.command.name if interaction.command else 'unknown'
    logging.exception('Slash command failed: %s', command_name, exc_info=error)
    message = 'Something went wrong while processing that command. Please try again.'
    if isinstance(error, app_commands.CommandInvokeError) and error.original:
        if 'already claimed' in str(error.original).lower():
            message = 'You have already claimed today\'s reward. Come back tomorrow.'
    try:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
    except discord.HTTPException:
        logging.exception('Unable to send slash command error response')


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return

    activity_key = (message.guild.id, message.author.id)
    now = time.monotonic()
    activity = message_activity[activity_key]
    activity.append(now)
    while activity and now - activity[0] > 60:
        activity.popleft()
    if len(activity) == 100:
        logging.warning('High message activity detected: guild=%s user=%s messages_last_60s=%s', message.guild.id, message.author.id, len(activity))

    guild_settings = game.guild_settings(str(message.guild.id))
    if not guild_settings.get('enabled', True):
        return
    profile = game.ensure_profile(
        str(message.guild.id),
        str(message.author.id),
        message.author.display_name,
        str(message.author.display_avatar.url),
    )
    drop_every = int(guild_settings.get('messages_per_drop') or settings.drop_every_messages)
    _, reached = game.count_message(profile['id'], drop_every)
    if not reached:
        return

    part = game.choose_part()
    quantity = game.grant_part(profile, part)
    drop_channel_id = guild_settings.get('drop_channel_id')
    if not drop_channel_id:
        logging.warning('No drop channel configured for guild %s; drop was saved but not announced', message.guild.id)
        return

    drop_channel = message.guild.get_channel(int(drop_channel_id))
    if not isinstance(drop_channel, discord.TextChannel):
        logging.warning('Configured drop channel %s is unavailable in guild %s', drop_channel_id, message.guild.id)
        return

    weapon = part['weapons']
    owned_parts, total_parts = game.collection_progress(profile['id'], part['weapon_id'])
    content = (
        '# Weapon Part Drop!\n'
        f'**{weapon["name"]} — {part["name"]}**\n\n'
        f'**Player:** {message.author.mention}\n'
        f'**Rarity:** {RARITY_NAMES.get(part["rarity"], "Unknown")}\n'
        f'**Quantity owned:** {quantity}\n'
        f'**Weapon collection:** {owned_parts}/{total_parts} parts\n'
        f'*A drop was triggered after {drop_every} community messages.*'
    )
    await drop_channel.send(view=v2_view(
        content,
        color=RARITY_COLORS.get(part['rarity'], 0x5865F2),
        image_url=weapon['image_url'],
    ))


@tree.command(name='set-drop-channel', description='Set the channel where weapon drops are announced')
@app_commands.describe(channel='The text channel for all weapon drop announcements')
async def set_drop_channel(interaction: discord.Interaction, channel: discord.TextChannel):
    if not is_game_admin(interaction):
        return await interaction.response.send_message('Only the configured game administrator can use this command.', ephemeral=True)
    if not interaction.guild:
        return await interaction.response.send_message('This command can only be used in a server.', ephemeral=True)
    game.set_drop_channel(str(interaction.guild.id), str(channel.id))
    await interaction.response.send_message(
        f'Weapon drops will now be announced in {channel.mention}.',
        ephemeral=True,
    )


@tree.command(name='set-drop-rate', description='Set how many messages trigger a drop')
@app_commands.describe(messages='Number of community messages per drop')
async def set_drop_rate(interaction: discord.Interaction, messages: app_commands.Range[int, 1, 10000]):
    if not admin_only(interaction):
        return await interaction.response.send_message('This admin command is restricted to the configured game administrator.', ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    game.set_drop_rate(str(interaction.guild.id), messages)
    await interaction.followup.send(f'Drop rate updated: one drop every **{messages} messages**.', ephemeral=True)


@tree.command(name='set-drops-enabled', description='Enable or disable drops in this server')
@app_commands.describe(enabled='Whether message counting and drops are enabled')
async def set_drops_enabled(interaction: discord.Interaction, enabled: bool):
    if not admin_only(interaction):
        return await interaction.response.send_message('This admin command is restricted to the configured game administrator.', ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    game.set_enabled(str(interaction.guild.id), enabled)
    await interaction.followup.send(f'Drops are now **{"enabled" if enabled else "disabled"}**.', ephemeral=True)


@tree.command(name='game-settings', description='View game settings for this server')
async def game_settings(interaction: discord.Interaction):
    if not interaction.guild:
        return await interaction.response.send_message('This command can only be used in a server.', ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    values = game.guild_settings(str(interaction.guild.id))
    channel = f'<#{values["drop_channel_id"]}>' if values.get('drop_channel_id') else 'Not configured'
    await interaction.followup.send(
        f'**Drops:** {"Enabled" if values.get("enabled", True) else "Disabled"}\n'
        f'**Messages per drop:** {values.get("messages_per_drop", settings.drop_every_messages)}\n'
        f'**Announcement channel:** {channel}', ephemeral=True,
    )


def admin_only(interaction: discord.Interaction) -> bool:
    return bool(interaction.guild) and is_game_admin(interaction)


async def admin_target_profile(interaction: discord.Interaction, user: discord.Member | discord.User):
    return game.ensure_profile(
        str(interaction.guild.id),
        str(user.id),
        user.display_name,
        str(user.display_avatar.url),
    )


@tree.command(name='admin-add-credits', description='Admin: add credits to a player')
@app_commands.describe(user='The player to receive credits', amount='Credits to add')
async def admin_add_credits(interaction: discord.Interaction, user: discord.Member, amount: app_commands.Range[int, 1, 1_000_000]):
    if not admin_only(interaction):
        return await interaction.response.send_message('This admin command is restricted to the configured game administrator.', ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    profile = await admin_target_profile(interaction, user)
    balance = game.admin_add_credits(profile, amount)
    await interaction.followup.send(
        f'Added **{amount:,} Credits** to {user.mention}. New balance: **{balance:,} Credits**.',
        ephemeral=True,
    )


@tree.command(name='admin-give-key', description='Admin: give keys to a player')
@app_commands.describe(user='The player to receive keys', color='green, purple, or orange', quantity='Number of keys')
@app_commands.choices(color=[
    app_commands.Choice(name='Green Key', value='green'),
    app_commands.Choice(name='Purple Key', value='purple'),
    app_commands.Choice(name='Orange Key', value='orange'),
])
async def admin_give_key(interaction: discord.Interaction, user: discord.Member, color: app_commands.Choice[str], quantity: app_commands.Range[int, 1, 100]):
    if not admin_only(interaction):
        return await interaction.response.send_message('This admin command is restricted to the configured game administrator.', ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    profile = await admin_target_profile(interaction, user)
    new_quantity = game.admin_give_key(profile, color.value, quantity)
    await interaction.followup.send(
        f'Gave **{color.name} ×{quantity}** to {user.mention}. New total: **{new_quantity}**.',
        ephemeral=True,
    )


async def admin_part_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    if not admin_only(interaction):
        return []
    choices = []
    for row in game.all_parts(current)[:25]:
        weapon = row.get('weapons') or {}
        label = f'{weapon.get("name", "Unknown")} — {row["name"]} ({RARITY_NAMES.get(row["rarity"], "Unknown")})'
        choices.append(app_commands.Choice(name=label[:100], value=row['id']))
    return choices


@tree.command(name='admin-give-part', description='Admin: give a weapon part to a player')
@app_commands.describe(user='The player to receive the part', part_id='Weapon part', quantity='Number of parts')
@app_commands.autocomplete(part_id=admin_part_autocomplete)
async def admin_give_part(interaction: discord.Interaction, user: discord.Member, part_id: str, quantity: app_commands.Range[int, 1, 100]):
    if not admin_only(interaction):
        return await interaction.response.send_message('This admin command is restricted to the configured game administrator.', ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    profile = await admin_target_profile(interaction, user)
    try:
        part, new_quantity = game.admin_give_part(profile, part_id, quantity)
    except ValueError as ex:
        return await interaction.followup.send(str(ex), ephemeral=True)
    await interaction.followup.send(
        f'Gave **{part["weapons"]["name"]} — {part["name"]} ×{quantity}** to {user.mention}. New total: **{new_quantity}**.',
        ephemeral=True,
    )


@tree.command(name='admin-reset-player', description='Admin: reset a player collection and progress')
@app_commands.describe(user='The player to reset', confirm='Set to True to confirm the destructive reset')
async def admin_reset_player(interaction: discord.Interaction, user: discord.Member, confirm: bool = False):
    if not admin_only(interaction):
        return await interaction.response.send_message('This admin command is restricted to the configured game administrator.', ephemeral=True)
    if not confirm:
        return await interaction.response.send_message('This deletes the player inventory, keys, credits progress, and message progress. Run the command again with `confirm: True`.', ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    profile = await admin_target_profile(interaction, user)
    game.admin_reset_player(profile)
    await interaction.followup.send(f'Reset game progress for {user.mention}. Starting credits restored to 500.', ephemeral=True)


@tree.command(name='admin-view-player', description='Admin: view a player game summary')
@app_commands.describe(user='The player to inspect')
async def admin_view_player(interaction: discord.Interaction, user: discord.Member):
    if not admin_only(interaction):
        return await interaction.response.send_message('This admin command is restricted to the configured game administrator.', ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    profile = await admin_target_profile(interaction, user)
    summary = game.admin_player_summary(profile)
    keys = summary['keys']
    content = (
        f'# Admin Player View: {summary["display_name"]}\n\n'
        f'**Discord ID:** `{summary["discord_user_id"]}`\n'
        f'**Credits:** {summary["credits"]:,}\n'
        f'**Messages:** {summary["message_count"]:,}\n'
        f'**Total drops:** {summary["total_drops"]:,}\n'
        f'**Boxes opened:** {summary["total_boxes_opened"]:,}\n'
        f'**Experience:** {summary["experience"]:,}\n'
        f'**Parts:** {summary["unique_parts"]} unique / {summary["total_parts"]} total\n'
        f'**Keys:** Green {keys["green"]} · Purple {keys["purple"]} · Orange {keys["orange"]}'
    )
    await interaction.followup.send(view=v2_view(content, color=0xEF4444), ephemeral=True)


@tree.command(name='profile', description='View a profile and collection progress')
@app_commands.describe(user='The player to view')
async def profile(interaction: discord.Interaction, user: discord.Member | None = None):
    if not interaction.guild:
        return await interaction.response.send_message('This command can only be used in a server.', ephemeral=True)
    await interaction.response.defer()
    p = await profile_for(interaction, user)
    stats = game.profile_stats(p)
    content = (
        f'# Profile: {p["display_name"]}\n\n'
        f'**Credits:** {p["credits"]:,}\n'
        f'**Level / XP:** {1 + p["experience"] // 100} / {p["experience"]:,}\n'
        f'**Messages:** {p["message_count"]:,} ({p["message_count"] % settings.drop_every_messages}/{settings.drop_every_messages})\n'
        f'**Parts:** {stats["unique_parts"]} unique / {stats["total_parts"]} total\n'
        f'**Weapons with progress:** {stats["weapons_with_parts"]}/{stats["total_weapons"]}\n'
        f'**Keys:** Green {stats["keys"]["green"]} · Purple {stats["keys"]["purple"]} · Orange {stats["keys"]["orange"]}'
    )
    await interaction.followup.send(view=v2_view(content))


@tree.command(name='inventory', description='View collected weapon parts')
@app_commands.describe(page='Inventory page number')
async def inventory(interaction: discord.Interaction, page: app_commands.Range[int, 1, 20] = 1):
    await interaction.response.defer()
    p = await profile_for(interaction)
    rows = game.inventory(p['id'])
    if not rows:
        return await interaction.followup.send(
            f'Your inventory is empty. Send {settings.drop_every_messages} messages to receive your first drop.',
            ephemeral=True,
        )
    progress = game.inventory_progress(p['id'], rows)
    page_size = 20
    start = (page - 1) * page_size
    selected_rows = rows[start:start + page_size]
    if not selected_rows:
        return await interaction.followup.send(f'Inventory page {page} is empty. You have {len(rows)} collected part types.', ephemeral=True)
    lines = [
        f'• {r["weapon_parts"]["weapons"]["name"]} — {r["weapon_parts"]["name"]} ×{r["quantity"]} '
        f'({progress.get(r["weapon_parts"].get("weapon_id"), (0, 0))[0]}/{progress.get(r["weapon_parts"].get("weapon_id"), (0, 0))[1]} parts) '
        f'({RARITY_NAMES.get(r["weapon_parts"]["rarity"], "-")})'
        for r in selected_rows
    ]
    total_pages = max(1, (len(rows) + page_size - 1) // page_size)
    await interaction.followup.send(view=v2_view(f'# Part Inventory · Page {page}/{total_pages}\n\n' + '\n'.join(lines), color=0x22C55E))


@tree.command(name='help', description='Learn how to play Lost In Extraction')
async def help_command(interaction: discord.Interaction):
    content = (
        '# Lost In Extraction · How to Play\n\n'
        'Send messages in the community to progress toward a random weapon-part drop. Duplicate parts are kept and can be sold.\n\n'
        '**Player commands**\n'
        '`/profile` · View credits, level, XP, keys, and progress.\n'
        '`/inventory [page]` · View collected parts and weapon progress.\n'
        '`/collection [page]` · View every weapon and completion status.\n'
        '`/leaderboard` · See the community rankings.\n'
        '`/daily` · Claim one daily reward.\n'
        '`/shop` · View key prices.\n'
        '`/buy` · Purchase a key.\n'
        '`/open-key` · Open a key for a random part.\n'
        '`/sell` · Sell duplicate parts for Credits.\n\n'
        '**Drop rule**\n'
        f'Every {settings.drop_every_messages} human messages count toward a drop. Drops are announced in the configured drop channel.'
    )
    await interaction.response.send_message(view=v2_view(content, color=0x5865F2))


@tree.command(name='collection', description='View weapon collection completion')
@app_commands.describe(page='Collection page number')
async def collection(interaction: discord.Interaction, page: app_commands.Range[int, 1, 10] = 1):
    await interaction.response.defer()
    p = await profile_for(interaction)
    rows = game.collection(p['id'])
    page_size = 15
    start = (page - 1) * page_size
    selected = rows[start:start + page_size]
    if not selected:
        return await interaction.followup.send(f'Collection page {page} is empty.', ephemeral=True)
    lines = []
    for row in selected:
        status = 'COMPLETE' if row['completed'] else 'In progress'
        lines.append(f'• **{row["name"]}** — {row["owned"]}/{row["total"]} parts · {status}')
    total_pages = max(1, (len(rows) + page_size - 1) // page_size)
    await interaction.followup.send(view=v2_view(
        f'# Weapon Collection · Page {page}/{total_pages}\n\n' + '\n'.join(lines), color=0xA855F7,
    ))


@tree.command(name='leaderboard', description='View community game rankings')
@app_commands.describe(kind='Ranking category', page='Leaderboard page number')
@app_commands.choices(kind=[
    app_commands.Choice(name='Drops', value='drops'),
    app_commands.Choice(name='Messages', value='messages'),
    app_commands.Choice(name='Credits', value='credits'),
    app_commands.Choice(name='Collection XP', value='collection'),
])
async def leaderboard(interaction: discord.Interaction, kind: app_commands.Choice[str] = None, page: app_commands.Range[int, 1, 10] = 1):
    if not interaction.guild:
        return await interaction.response.send_message('This command can only be used in a server.', ephemeral=True)
    await interaction.response.defer()
    category = kind.value if kind else 'drops'
    rows = game.leaderboard(str(interaction.guild.id), category, limit=10, offset=(page - 1) * 10)
    if not rows:
        return await interaction.followup.send('There are no ranked players yet.', ephemeral=True)
    labels = {'drops': 'Drops', 'messages': 'Messages', 'credits': 'Credits', 'collection': 'Collection XP'}
    lines = [f'**{index}.** {row["display_name"]} — **{row["_score"]:,}** {labels[category]}' for index, row in enumerate(rows, start=((page - 1) * 10) + 1)]
    await interaction.followup.send(view=v2_view(f'# Leaderboard · {labels[category]} · Page {page}\n\n' + '\n'.join(lines), color=0xF59E0B))


@tree.command(name='daily', description='Claim your daily reward')
async def daily(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    p = await profile_for(interaction)
    try:
        reward = game.daily_reward(p['id'])
    except Exception as ex:
        if 'already claimed' in str(ex).lower():
            return await interaction.followup.send('You have already claimed today\'s reward. Come back tomorrow.', ephemeral=True)
        raise
    await interaction.followup.send(
        f'**Daily reward claimed!** Day streak: **{reward["daily_streak"]}**\n'
        f'Received **{reward["credits_reward"]:,} Credits**, **{reward["key_color"].title()} Key ×{reward["key_amount"]}**, and **{reward["xp_reward"]} XP**.',
        ephemeral=True,
    )


@tree.command(name='claim-level-reward', description='Claim an available level reward')
async def claim_level_reward(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    p = await profile_for(interaction)
    reward = game.level_reward(p['id'])
    if reward['already_claimed']:
        return await interaction.followup.send(f'No new level reward is available. Current level: **{reward["level"]}**.', ephemeral=True)
    await interaction.followup.send(f'Level **{reward["level"]}** reward claimed: **{reward["credits_reward"]:,} Credits**.', ephemeral=True)


@tree.command(name='shop', description='View the key shop and prices')
async def shop(interaction: discord.Interaction):
    lines = [f'**{KEY_LABELS[c]}** — {KEY_PRICES[c]:,} Credits' for c in KEY_PRICES]
    content = '# Key Shop\n\n' + '\n'.join(lines) + '\n\nUse `/buy color quantity` to purchase keys.'
    await interaction.response.send_message(view=v2_view(content, color=0xF59E0B))


@tree.command(name='buy', description='Buy keys from the shop')
@app_commands.describe(color='green, purple, or orange', quantity='quantity')
async def buy(interaction: discord.Interaction, color: str, quantity: app_commands.Range[int, 1, 10] = 1):
    await interaction.response.defer()
    p = await profile_for(interaction)
    try:
        total = game.buy_key(p, color.lower(), quantity)
    except ValueError as ex:
        return await interaction.followup.send(str(ex), ephemeral=True)
    content = f'# Purchase Complete\n\nBought **{KEY_LABELS[color.lower()]} ×{quantity}**.\nSpent **{total:,} Credits**.'
    await interaction.followup.send(view=v2_view(content, color=0x22C55E))


@tree.command(name='open-key', description='Use a key to open a random part box')
@app_commands.describe(color='green, purple, or orange')
async def open_key(interaction: discord.Interaction, color: str):
    await interaction.response.defer()
    p = await profile_for(interaction)
    try:
        part, quantity = game.open_key(p, color.lower())
    except ValueError as ex:
        return await interaction.followup.send(str(ex), ephemeral=True)
    weapon = part['weapons']
    owned_parts, total_parts = game.collection_progress(p['id'], part['weapon_id'])
    content = (
        '# Key Opened!\n'
        f'**{weapon["name"]} — {part["name"]}**\n\n'
        f'**Rarity:** {RARITY_NAMES.get(part["rarity"], "Unknown")}\n'
        f'**Quantity owned:** {quantity}\n'
        f'**Weapon collection:** {owned_parts}/{total_parts} parts'
    )
    await interaction.followup.send(view=v2_view(
        content,
        color=RARITY_COLORS.get(part['rarity'], 0x5865F2),
        image_url=weapon['image_url'],
    ))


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
    await interaction.response.defer()
    p = await profile_for(interaction)
    try:
        value, name = game.sell(p, part_id, quantity)
    except ValueError as ex:
        return await interaction.followup.send(str(ex), ephemeral=True)
    await interaction.followup.send(view=v2_view(
        f'# Sale Complete\n\nSold **{name} ×{quantity}**.\nReceived **{value:,} Credits**.',
        color=0x22C55E,
    ))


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
