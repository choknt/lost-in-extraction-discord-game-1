import logging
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
        embed = discord.Embed(title='คุณได้รับชิ้นส่วนปืน!', description=f'**{weapon["name"]} — {part["name"]}**\nสะสมชิ้นส่วนนี้แล้ว: {quantity} ชิ้น\nจากการพูดคุยครบ {settings.drop_every} ข้อความ', color=RARITY_COLORS.get(part['rarity'], 0x5865F2))
        embed.add_field(name='ระดับ', value=RARITY_NAMES.get(part['rarity'], 'Unknown'))
        embed.set_thumbnail(url=weapon['image_url'])
        embed.set_footer(text='Lost In Extraction Discord Game 1')
        await message.channel.send(embed=embed)

@tree.command(name='profile', description='ดูโปรไฟล์และความคืบหน้าการสะสม')
@app_commands.describe(user='ผู้เล่นที่ต้องการดู')
async def profile(interaction: discord.Interaction, user: discord.Member | None = None):
    if not interaction.guild: return await interaction.response.send_message('ใช้คำสั่งนี้ในเซิร์ฟเวอร์เท่านั้น', ephemeral=True)
    p = await profile_for(interaction, user); stats = game.profile_stats(p)
    e = discord.Embed(title=f'โปรไฟล์ {p["display_name"]}', color=0x5865F2)
    if p.get('avatar_url'):
        e.set_thumbnail(url=p['avatar_url'])
    e.add_field(name='เครดิต', value=f'{p["credits"]:,}', inline=True)
    e.add_field(name='เลเวล/XP', value=f'{1 + p["experience"] // 100} / {p["experience"]:,}', inline=True)
    e.add_field(name='ข้อความ', value=f'{p["message_count"]:,} ({p["message_count"] % settings.drop_every}/{settings.drop_every})', inline=True)
    e.add_field(name='ชิ้นส่วน', value=f'{stats["unique_parts"]} แบบ / มีทั้งหมด {stats["total_parts"]} ชิ้น', inline=True)
    e.add_field(name='ปืนที่มีความคืบหน้า', value=f'{stats["weapons_with_parts"]}/{stats["total_weapons"]}', inline=True)
    e.add_field(name='กุญแจ', value=f'เขียว {stats["keys"]["green"]} · ม่วง {stats["keys"]["purple"]} · ส้ม {stats["keys"]["orange"]}', inline=False)
    await interaction.response.send_message(embed=e)

@tree.command(name='inventory', description='ดูชิ้นส่วนปืนในคลัง')
async def inventory(interaction: discord.Interaction):
    p = await profile_for(interaction); rows = game.inventory(p['id'])
    if not rows: return await interaction.response.send_message('คลังยังว่าง ลองคุยให้ครบ 20 ข้อความดูครับ')
    lines = [f'• {r["weapon_parts"]["weapons"]["name"]} — {r["weapon_parts"]["name"]} ×{r["quantity"]} ({RARITY_NAMES.get(r["weapon_parts"]["rarity"], "-")})' for r in rows[:25]]
    await interaction.response.send_message(embed=discord.Embed(title='คลังชิ้นส่วน', description='\n'.join(lines), color=0x22C55E))

@tree.command(name='shop', description='ดูร้านค้าและราคากุญแจ')
async def shop(interaction: discord.Interaction):
    lines = [f'**{KEY_LABELS[c]}** — {KEY_PRICES[c]:,} เครดิต' for c in KEY_PRICES]
    await interaction.response.send_message(embed=discord.Embed(title='ร้านค้า', description='\n'.join(lines) + '\n\nใช้ `/buy สี จำนวน` เพื่อซื้อกุญแจ', color=0xF59E0B))

@tree.command(name='buy', description='ซื้อกุญแจจากร้านค้า')
@app_commands.describe(color='green, purple หรือ orange', quantity='จำนวน')
async def buy(interaction: discord.Interaction, color: str, quantity: app_commands.Range[int, 1, 10] = 1):
    p = await profile_for(interaction)
    try: total = game.buy_key(p, color.lower(), quantity)
    except ValueError as ex: return await interaction.response.send_message(str(ex), ephemeral=True)
    await interaction.response.send_message(f'ซื้อ {KEY_LABELS[color.lower()]} จำนวน {quantity} ดอก สำเร็จ ใช้ {total:,} เครดิต')

@tree.command(name='open-key', description='ใช้กุญแจเปิดกล่องสุ่มชิ้นส่วน')
@app_commands.describe(color='green, purple หรือ orange')
async def open_key(interaction: discord.Interaction, color: str):
    p = await profile_for(interaction)
    try:
        part, quantity = game.open_key(p, color.lower())
    except ValueError as ex:
        return await interaction.response.send_message(str(ex), ephemeral=True)
    weapon = part['weapons']
    e = discord.Embed(title='เปิดกล่องสำเร็จ!', description=f'**{weapon["name"]} — {part["name"]}**\nมีชิ้นส่วนนี้แล้ว {quantity} ชิ้น', color=RARITY_COLORS.get(part['rarity'], 0x5865F2))
    e.add_field(name='ระดับ', value=RARITY_NAMES.get(part['rarity'], 'Unknown'))
    e.set_thumbnail(url=weapon['image_url'])
    await interaction.response.send_message(embed=e)

@tree.command(name='sell', description='ขายชิ้นส่วนตาม ID จากฐานข้อมูล')
@app_commands.describe(part_id='UUID ของชิ้นส่วน', quantity='จำนวน')
async def sell(interaction: discord.Interaction, part_id: str, quantity: app_commands.Range[int, 1, 100] = 1):
    p = await profile_for(interaction)
    try: value, name = game.sell(p, part_id, quantity)
    except ValueError as ex: return await interaction.response.send_message(str(ex), ephemeral=True)
    await interaction.response.send_message(f'ขาย {name} ×{quantity} ได้รับ {value:,} เครดิต')

bot.run(settings.discord_token)
