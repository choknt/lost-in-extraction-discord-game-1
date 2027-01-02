import asyncio
import json
import logging
import os
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import discord
from discord import app_commands
from supabase import create_client
from .config import Settings
from .game import GameService, RARITY_NAMES, RARITY_COLORS, KEY_PRICES, KEY_LABELS, KEY_RARITIES, KEY_LOOT_DESCRIPTIONS, EXTRACTION_DAILY_LIMIT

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
guild_settings_cache: dict[str, tuple[float, dict]] = {}
GUILD_SETTINGS_CACHE_TTL = 60


async def run_db(method, *args, **kwargs):
    return await asyncio.to_thread(method, *args, **kwargs)


def market_min_price(row: dict) -> int:
    item = row.get('loot_items') or {}
    rarity_floor = {1: 100, 2: 1_000, 3: 5_000, 4: 25_000, 5: 100_000}.get(int(item.get('rarity', 1)), 100)
    value_floor = max(1, round(int(item.get('loot_value', 0)) * 0.10))
    return max(rarity_floor, value_floor)


def market_system_price(row: dict) -> int:
    return max(1, market_min_price(row) * 70 // 100)


def market_expiry_label(value: str | None) -> str:
    if not value:
        return 'No expiry'
    try:
        expires = datetime.fromisoformat(value.replace('Z', '+00:00'))
        remaining = max(0, int((expires - datetime.now(timezone.utc)).total_seconds()))
        hours, remainder = divmod(remaining, 3600)
        minutes = remainder // 60
        return f'{hours}h {minutes}m left' if hours else f'{minutes}m left'
    except (TypeError, ValueError):
        return 'Expiry unavailable'


async def cached_guild_settings(guild_id: str):
    now = time.monotonic()
    cached = guild_settings_cache.get(guild_id)
    if cached and now - cached[0] < GUILD_SETTINGS_CACHE_TTL:
        return cached[1]
    values = await run_db(game.guild_settings, guild_id)
    guild_settings_cache[guild_id] = (now, values)
    return values


def invalidate_guild_settings(guild_id: str):
    guild_settings_cache.pop(guild_id, None)


class OwnedView(discord.ui.LayoutView):
    def __init__(self, *, owner_id: int, timeout: float = 300):
        super().__init__(timeout=timeout)
        self.owner_id = owner_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message('This menu belongs to another player.', ephemeral=True)
            return False
        return True


class MarketView(OwnedView):
    def __init__(self, profile: dict, balance: int):
        super().__init__(owner_id=int(profile['discord_user_id']))
        self.profile = profile
        content = (
            '# Marketplace\n\n'
            f'**Salvage Marks:** {balance:,}\n\n'
            'Salvage Marks are earned from successful Extraction runs and selling Loot to the system.\n\n'
            'Choose a Marketplace action:'
        )
        buttons = []
        for label, callback, style in (
            ('Buy from Players', self.buy, discord.ButtonStyle.primary),
            ('Sell Loot to System', self.sell_system, discord.ButtonStyle.success),
            ('Create Listing', self.create_listing, discord.ButtonStyle.primary),
            ('My Listings', self.my_listings, discord.ButtonStyle.secondary),
            ('Trade History', self.history, discord.ButtonStyle.secondary),
        ):
            button = discord.ui.Button(label=label, style=style)
            button.callback = callback
            buttons.append(button)
        self.add_item(discord.ui.Container(
            discord.ui.TextDisplay(content), button_row(*buttons[:2]),
            button_row(*buttons[2:4]), button_row(buttons[4]), accent_color=0xF59E0B,
        ))

    async def buy(self, interaction: discord.Interaction):
        listings = await run_db(game.market_listings, self.profile['guild_id'], 1000, 0)
        await interaction.response.edit_message(view=MarketListingsView(self.profile, listings, page=0))

    async def sell_system(self, interaction: discord.Interaction):
        rows = await run_db(game.market_inventory, self.profile['id'])
        await interaction.response.edit_message(view=MarketLootView(self.profile, rows, 'system', page=0))

    async def create_listing(self, interaction: discord.Interaction):
        rows = await run_db(game.market_inventory, self.profile['id'])
        await interaction.response.edit_message(view=MarketLootView(self.profile, rows, 'listing', page=0))

    async def my_listings(self, interaction: discord.Interaction):
        rows = await run_db(game.my_market_listings, self.profile['id'])
        await interaction.response.edit_message(view=MarketMyListingsView(self.profile, rows))

    async def history(self, interaction: discord.Interaction):
        rows = await run_db(game.market_history, self.profile['id'])
        await interaction.response.edit_message(view=MarketHistoryView(self.profile, rows))


class MarketLootModal(discord.ui.Modal):
    def __init__(self, profile: dict, row: dict, mode: str, page: int = 0):
        super().__init__(title='Sell Loot to System' if mode == 'system' else 'Create Marketplace Listing')
        self.profile, self.row, self.mode, self.page = profile, row, mode, page
        self.owned_quantity = int(row['quantity'])
        self.quantity = discord.ui.TextInput(
            label=f'Quantity (max {self.owned_quantity})',
            placeholder=f'Enter 1-{self.owned_quantity}',
            default='1',
            required=True,
            max_length=6,
        )
        self.add_item(self.quantity)
        if mode == 'listing':
            self.minimum_price = market_min_price(row)
            self.price = discord.ui.TextInput(label=f'Price per unit (min {self.minimum_price:,} SM)', placeholder=f'Minimum: {self.minimum_price:,}', required=True, max_length=12)
            self.add_item(self.price)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        try:
            quantity = int(str(self.quantity.value).strip())
            if quantity < 1:
                raise ValueError('Quantity must be at least 1')
            if quantity > self.owned_quantity:
                raise ValueError(f'Not enough Loot. You own {self.owned_quantity} item(s); maximum quantity is {self.owned_quantity}')
            if self.mode == 'system':
                result = await run_db(game.sell_loot_to_system, self.profile, self.row['loot_id'], quantity)
                text = (f'# Loot Sold to System\n\nSold **{result["loot_name"]} ×{result["quantity_sold"]:,}**.\n'
                        f'Received **{int(result["salvage_marks_received"]):,} Salvage Marks**.\n'
                        f'**Balance:** {int(result["salvage_marks_remaining"]):,}')
            else:
                price = int(str(self.price.value).strip())
                if price < self.minimum_price:
                    raise ValueError(f'Minimum price for this Loot is {self.minimum_price:,} Salvage Marks per item')
                result = await run_db(game.create_market_listing, self.profile, self.row['loot_id'], quantity, price)
                text = (f'# Listing Created\n\nListed **{result["loot_name"]} ×{result["quantity_listed"]:,}**\n'
                        f'Price: **{int(result["price_per_unit"]):,} Salvage Marks each**')
            await interaction.followup.send(view=v2_view(text, color=0x22C55E), ephemeral=True)
            rows = await run_db(game.market_inventory, self.profile['id'])
            await interaction.followup.send(view=MarketLootView(self.profile, rows, self.mode, self.page), ephemeral=True)
        except Exception as ex:
            await interaction.followup.send(view=v2_view(f'# Marketplace Error\n\n{ex}', color=0xEF4444), ephemeral=True)


class MarketLootView(OwnedView):
    def __init__(self, profile: dict, rows: list[dict], mode: str, page: int = 0):
        super().__init__(owner_id=int(profile['discord_user_id']))
        self.profile, self.rows, self.mode = profile, rows, mode
        self.page_size = 25
        self.total_pages = max(1, (len(rows) + self.page_size - 1) // self.page_size)
        self.page = min(max(page, 0), self.total_pages - 1)
        visible_rows = rows[self.page * self.page_size:(self.page + 1) * self.page_size]
        title = 'Sell Loot to System' if mode == 'system' else 'Create Marketplace Listing'
        description = 'Select Loot to sell for Salvage Marks at 70% of the Marketplace floor.' if mode == 'system' else 'Select Loot, then enter quantity and price. Listings expire after 24 hours.'
        if not self.rows:
            text = f'# {title}\n\nYou have no Loot available.'
            self.add_item(discord.ui.Container(discord.ui.TextDisplay(text), button_row(self.back), accent_color=0xF59E0B))
            return
        details = []
        options = []
        for row in visible_rows:
            item = row.get('loot_items') or {}
            name = item.get('display_name', 'Unknown Loot')
            slug = item.get('slug', row['loot_id'][:8])
            rarity = RARITY_NAMES.get(int(item.get('rarity', 1)), 'Unknown')
            value = int(item.get('loot_value', 0))
            system_value = market_system_price(row)
            if mode == 'listing':
                details.append(f'• **{name}** (`{slug}`) · {rarity} · Owned: **×{int(row["quantity"]):,}** · Minimum listing: **{market_min_price(row):,} SM**')
            else:
                details.append(f'• **{name}** (`{slug}`) · {rarity} · Owned: **×{int(row["quantity"]):,}** · System sale: **{system_value:,} SM each**')
            options.append(discord.SelectOption(
                label=f'{name} · Owned ×{int(row["quantity"]):,}', value=row['loot_id'],
                description=f'{rarity} · Wiki value {value:,}'[:100],
            ))
        select = discord.ui.Select(placeholder='Select one exact Loot item', options=options)
        select.callback = self.select
        previous = discord.ui.Button(label='Previous', style=discord.ButtonStyle.secondary, disabled=self.page <= 0)
        next_button = discord.ui.Button(label='Next', style=discord.ButtonStyle.primary, disabled=self.page >= self.total_pages - 1)
        previous.callback = self.previous
        next_button.callback = self.next
        self.add_item(discord.ui.Container(
            discord.ui.TextDisplay(f'# {title} · Page {self.page + 1}/{self.total_pages}\n\n{description}\n\n' + '\n'.join(details)),
            discord.ui.ActionRow(select), button_row(previous, next_button), button_row(self.back), accent_color=0xF59E0B,
        ))

    @property
    def back(self):
        button = discord.ui.Button(label='Back to Marketplace', style=discord.ButtonStyle.secondary)
        button.callback = self.go_back
        return button

    async def go_back(self, interaction: discord.Interaction):
        balance = await run_db(game.salvage_balance, self.profile['id'])
        await interaction.response.edit_message(view=MarketView(self.profile, balance))

    async def select(self, interaction: discord.Interaction):
        row = next(row for row in self.rows if row['loot_id'] == interaction.data['values'][0])
        await interaction.response.send_modal(MarketLootModal(self.profile, row, self.mode, self.page))

    async def previous(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=MarketLootView(self.profile, self.rows, self.mode, self.page - 1))

    async def next(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=MarketLootView(self.profile, self.rows, self.mode, self.page + 1))


class MarketSearchModal(discord.ui.Modal):
    def __init__(self, market_view):
        super().__init__(title='Search Marketplace')
        self.market_view = market_view
        self.search = discord.ui.TextInput(
            label='Loot name or slug',
            placeholder='Example: Diamond',
            default=market_view.search,
            required=False,
            max_length=80,
        )
        self.add_item(self.search)

    async def on_submit(self, interaction: discord.Interaction):
        search = str(self.search.value or '').strip()
        view = MarketListingsView(
            self.market_view.profile,
            self.market_view.source_rows,
            search=search,
            rarity=self.market_view.rarity,
            sort=self.market_view.sort,
        )
        await interaction.response.send_message(view=view, ephemeral=True)


class MarketListingsView(OwnedView):
    def __init__(self, profile: dict, rows: list[dict], page: int = 0, search: str = '', rarity: int | None = None, sort: str = 'newest'):
        super().__init__(owner_id=int(profile['discord_user_id']))
        self.profile, self.source_rows = profile, rows
        self.page_size, self.search, self.rarity, self.sort = 25, search, rarity, sort
        filtered = []
        for row in rows:
            item = row.get('loot_items') or {}
            name = f'{item.get("display_name", "")} {item.get("slug", "")}'.lower()
            if self.search.lower() not in name:
                continue
            if self.rarity is not None and int(item.get('rarity', 1)) != self.rarity:
                continue
            filtered.append(row)
        if sort == 'price':
            filtered.sort(key=lambda row: int(row.get('price_per_unit') or 0))
        elif sort == 'expiry':
            filtered.sort(key=lambda row: row.get('expires_at') or '')
        else:
            filtered.sort(key=lambda row: row.get('created_at') or '', reverse=True)
        self.rows = filtered
        total_pages = max(1, (len(filtered) + self.page_size - 1) // self.page_size)
        self.page = min(max(page, 0), total_pages - 1)
        visible_rows = filtered[self.page * self.page_size:(self.page + 1) * self.page_size]
        self.has_next = self.page < total_pages - 1
        filter_text = self.search or 'All Loot'
        rarity_text = RARITY_NAMES.get(self.rarity, 'All rarities') if self.rarity else 'All rarities'
        sort_text = {'newest': 'Newest', 'price': 'Lowest price', 'expiry': 'Soonest expiry'}.get(sort, 'Newest')
        if not visible_rows:
            text = f'# Buy from Players\n\nNo active listings match **{filter_text}** · {rarity_text}.'
            self.add_item(discord.ui.Container(
                discord.ui.TextDisplay(text), button_row(self.search_button, self.clear_button), button_row(self.back), accent_color=0xF59E0B,
            ))
            return
        options = []
        for row in visible_rows:
            item = row.get('loot_items') or {}
            seller = row.get('player_profiles') or {}
            options.append(discord.SelectOption(
                label=f'{item.get("display_name", "Loot")} · {int(row["price_per_unit"]):,} SM',
                value=row['id'],
                description=f'{row["remaining_quantity"]:,} available · {market_expiry_label(row.get("expires_at"))}'[:100],
            ))
        select = discord.ui.Select(placeholder='Select a listing to buy', options=options)
        select.callback = self.select
        rarity_select = discord.ui.Select(placeholder=f'Filter rarity: {rarity_text}', options=[
            discord.SelectOption(label='All rarities', value='all', default=self.rarity is None),
            *[discord.SelectOption(label=name, value=str(value), default=self.rarity == value) for value, name in RARITY_NAMES.items()],
        ])
        rarity_select.callback = self.filter_rarity
        previous = discord.ui.Button(label='Previous', style=discord.ButtonStyle.secondary, disabled=self.page <= 0)
        next_button = discord.ui.Button(label='Next', style=discord.ButtonStyle.primary, disabled=not self.has_next)
        previous.callback = self.previous
        next_button.callback = self.next
        self.add_item(discord.ui.Container(
            discord.ui.TextDisplay(
                f'# Buy from Players · Page {self.page + 1}/{total_pages}\n\n'
                f'Filter: **{filter_text}** · **{rarity_text}** · Sort: **{sort_text}**\n'
                'Select a listing to buy. **The seller pays a 7% marketplace tax.**'
            ),
            discord.ui.ActionRow(select), discord.ui.ActionRow(rarity_select),
            button_row(self.search_button, self.price_button, self.expiry_button, self.clear_button),
            button_row(previous, next_button), button_row(self.back), accent_color=0xF59E0B,
        ))

    @property
    def back(self):
        button = discord.ui.Button(label='Back to Marketplace', style=discord.ButtonStyle.secondary)
        button.callback = self.go_back
        return button

    @property
    def search_button(self):
        button = discord.ui.Button(label='Search', style=discord.ButtonStyle.primary)
        button.callback = self.search_listings
        return button

    @property
    def price_button(self):
        button = discord.ui.Button(label='Sort Price', style=discord.ButtonStyle.secondary)
        button.callback = self.sort_price
        return button

    @property
    def expiry_button(self):
        button = discord.ui.Button(label='Sort Expiry', style=discord.ButtonStyle.secondary)
        button.callback = self.sort_expiry
        return button

    @property
    def clear_button(self):
        button = discord.ui.Button(label='Clear Filters', style=discord.ButtonStyle.secondary, disabled=not (self.search or self.rarity or self.sort != 'newest'))
        button.callback = self.clear_filters
        return button

    async def go_back(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=MarketView(self.profile, await run_db(game.salvage_balance, self.profile['id'])))

    async def search_listings(self, interaction: discord.Interaction):
        await interaction.response.send_modal(MarketSearchModal(self))

    async def filter_rarity(self, interaction: discord.Interaction):
        value = interaction.data['values'][0]
        rarity = None if value == 'all' else int(value)
        await interaction.response.edit_message(view=MarketListingsView(self.profile, self.source_rows, rarity=rarity, search=self.search, sort=self.sort))

    async def sort_price(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=MarketListingsView(self.profile, self.source_rows, rarity=self.rarity, search=self.search, sort='price'))

    async def sort_expiry(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=MarketListingsView(self.profile, self.source_rows, rarity=self.rarity, search=self.search, sort='expiry'))

    async def clear_filters(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=MarketListingsView(self.profile, self.source_rows))

    async def select(self, interaction: discord.Interaction):
        listing = next(row for row in self.rows if row['id'] == interaction.data['values'][0])
        await interaction.response.send_modal(MarketBuyModal(self.profile, listing, self.page))

    async def previous(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=MarketListingsView(self.profile, self.source_rows, self.page - 1, self.search, self.rarity, self.sort))

    async def next(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=MarketListingsView(self.profile, self.source_rows, self.page + 1, self.search, self.rarity, self.sort))


class MarketBuyModal(discord.ui.Modal):
    def __init__(self, profile: dict, listing: dict, page: int = 0):
        super().__init__(title='Buy Marketplace Listing')
        self.profile, self.listing, self.page = profile, listing, page
        self.quantity = discord.ui.TextInput(label='Quantity', placeholder=f'Maximum: {listing["remaining_quantity"]}', default='1', required=True, max_length=6)
        self.add_item(self.quantity)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        try:
            quantity = int(str(self.quantity.value).strip())
            if quantity < 1:
                raise ValueError('Quantity must be at least 1')
            result = await run_db(game.buy_market_listing, self.profile, self.listing['id'], quantity)
            if int(result['quantity_bought']) == 0:
                text = (f'# Listing Expired\n\n**{result["loot_name"]}** was already expired.\n'
                        'The remaining Loot was returned to the seller.\n\n'
                        f'Your balance: **{int(result["buyer_balance"]):,} Salvage Marks**')
                color = 0xF59E0B
            else:
                text = (f'# Purchase Complete\n\nBought **{result["loot_name"]} ×{result["quantity_bought"]:,}**.\n'
                        f'Paid: **{int(result["gross_total"]):,} Salvage Marks**\n'
                        f'Seller tax (7%): **{int(result["tax"]):,} Salvage Marks**\n'
                        f'Your balance: **{int(result["buyer_balance"]):,}**')
                color = 0x22C55E
            await interaction.followup.send(view=v2_view(text, color=color), ephemeral=True)
            rows = await run_db(game.market_listings, self.profile['guild_id'], 1000, 0)
            await interaction.followup.send(view=MarketListingsView(self.profile, rows, page=0), ephemeral=True)
        except Exception as ex:
            await interaction.followup.send(view=v2_view(f'# Marketplace Error\n\n{ex}', color=0xEF4444), ephemeral=True)


class MarketMyListingsView(OwnedView):
    def __init__(self, profile: dict, rows: list[dict]):
        super().__init__(owner_id=int(profile['discord_user_id']))
        self.profile, self.rows = profile, rows
        if not rows:
            text = '# My Listings\n\nYou have no active listings.\n\nActive listings expire after 24 hours.'
            self.add_item(discord.ui.Container(discord.ui.TextDisplay(text), button_row(self.back), accent_color=0xF59E0B))
            return
        select = discord.ui.Select(placeholder='Select a listing to cancel', options=[
            discord.SelectOption(label=f'{(row.get("loot_items") or {}).get("display_name", "Loot")} ×{row["remaining_quantity"]:,}', value=row['id'], description=f'{int(row["price_per_unit"]):,} Salvage Marks each')
            for row in rows[:25]
        ])
        select.callback = self.cancel
        self.add_item(discord.ui.Container(discord.ui.TextDisplay('# My Listings\n\nSelect an active listing to cancel and return the remaining Loot. Listings expire after 24 hours.'), discord.ui.ActionRow(select), button_row(self.back), accent_color=0xF59E0B))

    @property
    def back(self):
        button = discord.ui.Button(label='Back to Marketplace', style=discord.ButtonStyle.secondary)
        button.callback = self.go_back
        return button

    async def go_back(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=MarketView(self.profile, await run_db(game.salvage_balance, self.profile['id'])))

    async def cancel(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        try:
            result = await run_db(game.cancel_market_listing, self.profile, interaction.data['values'][0])
            await interaction.followup.send(view=v2_view(f'# Listing Cancelled\n\nReturned **{result["loot_name"]} ×{result["quantity_returned"]:,}** to your Loot inventory.', color=0x22C55E), ephemeral=True)
            rows = await run_db(game.my_market_listings, self.profile['id'])
            await interaction.followup.send(view=MarketMyListingsView(self.profile, rows), ephemeral=True)
        except Exception as ex:
            await interaction.followup.send(view=v2_view(f'# Marketplace Error\n\n{ex}', color=0xEF4444), ephemeral=True)


class MarketHistoryView(OwnedView):
    def __init__(self, profile: dict, rows: list[dict]):
        super().__init__(owner_id=int(profile['discord_user_id']))
        lines = ['# Trade History\n']
        if not rows:
            lines.append('No Marketplace trades recorded yet.')
        for row in rows[:10]:
            item = row.get('loot_items') or {}
            lines.append(f'• **{item.get("display_name", "Loot")} ×{row["quantity"]:,}** · {int(row["gross_total"]):,} SM · Tax {int(row["tax"]):,} SM')
        self.add_item(discord.ui.Container(discord.ui.TextDisplay('\n'.join(lines)), button_row(self.back), accent_color=0xF59E0B))

    @property
    def back(self):
        button = discord.ui.Button(label='Back to Marketplace', style=discord.ButtonStyle.secondary)
        button.callback = self.go_back
        return button

    async def go_back(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=MarketView(self.profile, await run_db(game.salvage_balance, self.profile['id'])))


class ExtractionView(OwnedView):
    def __init__(self, profile: dict, zones: list[dict], weapons: list[dict],
                 selected_zone: str | None = None, selected_weapon: str | None = None,
                 daily_count: int = 0):
        super().__init__(owner_id=int(profile['discord_user_id']))
        self.profile = profile
        self.zones = zones
        self.weapons = weapons[:25]
        self.selected_zone = selected_zone
        self.selected_weapon = selected_weapon
        self.daily_count = daily_count
        zone_by_slug = {zone['slug']: zone for zone in zones}
        selected = zone_by_slug.get(selected_zone)
        zone_text = (f'# Extraction\n\nChoose an assembled weapon and an extraction zone.\n'
                     f'**Daily runs:** {daily_count}/{EXTRACTION_DAILY_LIMIT} used · '
                     f'{max(0, EXTRACTION_DAILY_LIMIT - daily_count)} remaining\n')
        if selected:
            zone_text += f'\n**Selected zone:** {selected["display_name"]} · {int(selected["entry_fee"]):,} Credits · {selected["success_percent"]}% success chance'
        zone_text += '\n\n**Extraction zones:**\n' + '\n'.join(
            f'• **{zone["display_name"]}** — {int(zone["entry_fee"]):,} Credits · {zone["success_percent"]}% success · '
            f'{RARITY_NAMES[zone["min_rarity"]]}–{RARITY_NAMES[zone["max_rarity"]]} Loot'
            for zone in zones
        )
        zone_select = discord.ui.Select(placeholder='Select an extraction zone', options=[
            discord.SelectOption(
                label=f'{zone["display_name"]} · {int(zone["entry_fee"]):,} Credits',
                value=zone['slug'],
                description=f'{zone["success_percent"]}% success · {zone["description"][:70]}',
                default=zone['slug'] == selected_zone,
            ) for zone in zones
        ])
        zone_select.callback = self.select_zone
        weapon_select = discord.ui.Select(
            placeholder='Select an assembled weapon',
            options=[
                discord.SelectOption(
                    label=f'{row["weapons"]["name"]} ({RARITY_NAMES.get(row["weapons"]["rarity"], "Unknown")})',
                    value=row['weapon_id'],
                    description='Fully assembled weapon',
                    default=row['weapon_id'] == selected_weapon,
                ) for row in self.weapons
            ],
        )
        weapon_select.callback = self.select_weapon
        confirm = discord.ui.Button(
            label='Start Extraction', style=discord.ButtonStyle.success,
            disabled=not (selected_zone and selected_weapon),
        )
        confirm.callback = self.start_extraction
        self.add_item(discord.ui.Container(
            discord.ui.TextDisplay(zone_text),
            discord.ui.ActionRow(zone_select),
            discord.ui.ActionRow(weapon_select),
            button_row(confirm),
            accent_color=0xF97316,
        ))

    async def select_zone(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=ExtractionView(
            self.profile, self.zones, self.weapons, interaction.data['values'][0], self.selected_weapon, self.daily_count,
        ))

    async def select_weapon(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=ExtractionView(
            self.profile, self.zones, self.weapons, self.selected_zone, interaction.data['values'][0], self.daily_count,
        ))

    async def start_extraction(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        try:
            result = await run_db(game.run_extraction, self.profile, self.selected_weapon, self.selected_zone)
            if result['success']:
                content = (
                    '# Extraction Successful\n\n'
                    f'**Zone:** {result["zone_name"]}\n'
                    f'**Weapon used:** {result["weapon_name"]}\n\n'
                    f'**Loot found:** {result["loot_name"]} ×{result["loot_quantity"]}\n'
                    f'**Loot rarity:** {RARITY_NAMES.get(result["loot_rarity"], "Unknown")}\n\n'
                    f'**Entry fee:** {int(result["entry_fee"]):,} Credits\n'
                    f'**Credits remaining:** {int(result["credits_remaining"]):,}\n'
                    f'**Salvage Marks earned:** {int(result["salvage_marks_awarded"]):,}\n'
                    f'**Salvage Marks balance:** {int(result["salvage_marks_remaining"]):,}\n'
                    f'**Daily runs:** {result["daily_runs"]}/{result["daily_limit"]}'
                )
                view = v2_view(content, color=RARITY_COLORS.get(result['loot_rarity'], 0xF97316), image_url=result['loot_icon_url'])
            else:
                content = (
                    '# Extraction Failed\n\n'
                    f'You did not extract any Loot from **{result["zone_name"]}**.\n'
                    f'**Weapon used:** {result["weapon_name"]}\n\n'
                    f'**Entry fee lost:** {int(result["entry_fee"]):,} Credits\n'
                    f'**Credits remaining:** {int(result["credits_remaining"]):,}\n'
                    f'**Salvage Marks:** {int(result["salvage_marks_remaining"]):,}\n'
                    f'**Daily runs:** {result["daily_runs"]}/{result["daily_limit"]}\n\n'
                    'Your assembled weapon was not lost.'
                )
                view = v2_view(content, color=0xEF4444)
        except Exception as ex:
            view = v2_view(f'# Unable to Start Extraction\n\n{ex}', color=0xEF4444)
        await interaction.followup.edit_message(interaction.message.id, view=view)


class ExtractionHistoryView(OwnedView):
    def __init__(self, profile: dict, rows: list[dict], page: int = 0):
        super().__init__(owner_id=int(profile['discord_user_id']))
        self.profile = profile
        self.rows = rows
        self.page = page
        page_size = 8
        total_pages = max(1, (len(rows) + page_size - 1) // page_size)
        selected = rows[page * page_size:(page + 1) * page_size]
        lines = [f'# Extraction History · Page {page + 1}/{total_pages}\n']
        if not selected:
            lines.append('No extraction runs recorded yet.')
        for row in selected:
            weapon = row.get('weapons') or {}
            loot = row.get('loot_items') or {}
            status = 'SUCCESS' if row['success'] else 'FAILED'
            result = f'{loot.get("display_name", "No Loot")} ×{row["loot_quantity"]}' if row['success'] else 'No Loot'
            timestamp = str(row.get('created_at', '')).replace('T', ' ')[:16]
            lines.append(
                f'**{status}** · {row["zone_slug"].replace("_", " ").title()}\n'
                f'• Weapon: {weapon.get("name", "Unknown")}\n'
                f'• Result: {result}\n'
                f'• Entry fee: {int(row["entry_fee"]):,} Credits · {timestamp}\n'
            )
        previous = discord.ui.Button(label='Previous', style=discord.ButtonStyle.secondary, disabled=page <= 0)
        next_button = discord.ui.Button(label='Next', style=discord.ButtonStyle.primary, disabled=page >= total_pages - 1)
        previous.callback = self.previous
        next_button.callback = self.next
        self.add_item(discord.ui.Container(
            discord.ui.TextDisplay('\n'.join(lines).rstrip()),
            button_row(previous, next_button),
            accent_color=0xF97316,
        ))

    async def previous(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=ExtractionHistoryView(self.profile, self.rows, self.page - 1))

    async def next(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=ExtractionHistoryView(self.profile, self.rows, self.page + 1))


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


def button_row(*buttons: discord.ui.Button) -> discord.ui.ActionRow:
    return discord.ui.ActionRow(*buttons)


class ShopView(OwnedView):
    def __init__(self, profile: dict):
        super().__init__(owner_id=int(profile['discord_user_id']))
        self.profile = profile
        content = '# Shop\n\n**Select a key to purchase:**\n\n'
        content += '\n'.join(f'**{KEY_LABELS[color]}** — {KEY_PRICES[color]:,} Credits each' for color in KEY_PRICES)
        content += f'\n\n**Your Credits:** {int(profile["credits"]):,}'
        select = discord.ui.Select(placeholder='Make a selection', options=[
            discord.SelectOption(label=KEY_LABELS[color], value=color, description=f'{KEY_PRICES[color]:,} Credits each')
            for color in KEY_PRICES
        ])
        select.callback = self.select_key
        self.add_item(discord.ui.Container(
            discord.ui.TextDisplay(content),
            discord.ui.ActionRow(select),
            accent_color=0xF59E0B,
        ))

    async def select_key(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=PurchaseView(self.profile, interaction.data['values'][0]))


class PurchaseView(OwnedView):
    def __init__(self, profile: dict, color: str, message: str | None = None):
        super().__init__(owner_id=int(profile['discord_user_id']))
        self.profile = profile
        self.color = color
        text = message or (
            f'# Buy {KEY_LABELS[color]}\n\n'
            f'**Your Credits:** {int(profile["credits"]):,}\n\n'
            'Choose how many keys to buy:'
        )
        buttons = []
        for quantity in (1, 10, 100, 1000):
            button = discord.ui.Button(label=f'+{quantity:,} ({KEY_PRICES[color] * quantity:,})', style=discord.ButtonStyle.primary)
            button.custom_id = f'purchase:{quantity}'
            button.callback = self.purchase
            buttons.append(button)
        back = discord.ui.Button(label='Back to Shop', style=discord.ButtonStyle.secondary)
        back.callback = self.back
        self.add_item(discord.ui.Container(
            discord.ui.TextDisplay(text),
            button_row(*buttons),
            button_row(back),
            accent_color=0x22C55E,
        ))

    async def purchase(self, interaction: discord.Interaction):
        quantity = int(interaction.data['custom_id'].split(':')[1])
        await interaction.response.defer(ephemeral=True)
        try:
            total = await run_db(game.buy_key, self.profile, self.color, quantity)
            keys = (await run_db(game.keys, self.profile['id']))[self.color]
            balance = await run_db(game.profile_balance, self.profile['id'])
            message = (f'# Purchase Complete\n\nBought **{KEY_LABELS[self.color]} ×{quantity:,}**.\n'
                       f'Spent **{total:,} Credits**.\n**Keys owned:** {keys:,}\n**Credits remaining:** {balance:,}')
        except Exception as ex:
            message = f'Purchase failed: {ex}'
        await interaction.followup.edit_message(interaction.message.id, view=PurchaseView({**self.profile, 'credits': (await run_db(game.profile_balance, self.profile['id']))}, self.color, message))

    async def back(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=ShopView(self.profile))


class OpenKeyView(OwnedView):
    def __init__(self, profile: dict, keys: dict | None = None):
        super().__init__(owner_id=int(profile['discord_user_id']))
        self.profile = profile
        keys = keys or {'green': 0, 'purple': 0, 'orange': 0}
        content = '# Open Keys\n\n**Select a key type:**\n\n' + '\n'.join(
            f'**{KEY_LABELS[color]}** — {keys[color]:,} available' for color in KEY_RARITIES
        )
        select = discord.ui.Select(placeholder='Make a selection', options=[
            discord.SelectOption(label=f'{KEY_LABELS[color]} ({keys[color]:,})', value=color, description=KEY_LOOT_DESCRIPTIONS[color])
            for color in KEY_RARITIES
        ])
        select.callback = self.select_key
        self.add_item(discord.ui.Container(
            discord.ui.TextDisplay(content),
            discord.ui.ActionRow(select),
            accent_color=0xA855F7,
        ))

    async def select_key(self, interaction: discord.Interaction):
        color = interaction.data['values'][0]
        keys = await run_db(game.keys, self.profile['id'])
        await interaction.response.edit_message(view=OpenQuantityView(self.profile, color, keys[color]))


class OpenQuantityView(OwnedView):
    def __init__(self, profile: dict, color: str, available: int):
        super().__init__(owner_id=int(profile['discord_user_id']))
        self.profile = profile
        self.color = color
        available = available
        content = (f'# Open {KEY_LABELS[color]}\n\n**Available:** {available:,}\n'
                   f'**Loot pool:** {KEY_LOOT_DESCRIPTIONS[color]}\n\nChoose how many boxes to open:')
        buttons = []
        for quantity in (1, 5, 10, 100, 1000):
            button = discord.ui.Button(label=f'{quantity:,} box' if quantity == 1 else f'{quantity:,} boxes', style=discord.ButtonStyle.primary, disabled=quantity > available)
            button.custom_id = f'open:{quantity}'
            button.callback = self.open_boxes
            buttons.append(button)
        back = discord.ui.Button(label='Back to Keys', style=discord.ButtonStyle.secondary)
        back.callback = self.back
        self.add_item(discord.ui.Container(
            discord.ui.TextDisplay(content),
            button_row(*buttons),
            button_row(back),
            accent_color=RARITY_COLORS[KEY_RARITIES[color]],
        ))

    async def open_boxes(self, interaction: discord.Interaction):
        quantity = int(interaction.data['custom_id'].split(':')[1])
        await interaction.response.defer(ephemeral=True)
        try:
            _, rewards = await run_db(game.open_keys_batch, self.profile, self.color, quantity)
            lines = [f'• **{row["weapons"]["name"]} — {row["name"]}** ×{row["quantity_opened"]}' for row in rewards]
            hidden = max(0, len(lines) - 30)
            lines = lines[:30]
            if hidden:
                lines.append(f'…and {hidden} more reward types.')
            content = (f'# Boxes Opened\n\nOpened **{quantity:,} {KEY_LABELS[self.color]}**.\n\n'
                       + ('\n'.join(lines) if lines else 'No rewards were returned.'))
            if len(content) > 3900:
                content = content[:3860].rstrip() + '\n…\n[Output shortened to fit Discord limits.]'
            view = v2_view(content, color=RARITY_COLORS[KEY_RARITIES[self.color]])
        except Exception as ex:
            view = v2_view(f'# Unable to Open Boxes\n\n{ex}', color=0xEF4444)
        await interaction.followup.edit_message(interaction.message.id, view=view)

    async def back(self, interaction: discord.Interaction):
        keys = await run_db(game.keys, self.profile['id'])
        await interaction.response.edit_message(view=OpenKeyView(self.profile, keys))


class CollectionView(discord.ui.LayoutView):
    def __init__(self, rows: list[dict], page: int = 0):
        super().__init__(timeout=300)
        self.rows = sorted(rows, key=lambda row: (row['rarity'], row['name']))
        self.page = page
        page_size = 8
        selected = self.rows[page * page_size:(page + 1) * page_size]
        lines = []
        current_rarity = None
        for row in selected:
            if row['rarity'] != current_rarity:
                if lines:
                    lines.append('')
                current_rarity = row['rarity']
                lines.append(f'**{RARITY_NAMES[row["rarity"]].upper()}**')
            status = 'COMPLETED' if row['completed'] else 'In progress'
            lines.append(f'• **{row["name"]}** — {row["owned"]}/{row["total"]} parts · {status}')
        total_pages = max(1, (len(self.rows) + page_size - 1) // page_size)
        collection_text = discord.ui.TextDisplay(f'# Weapon Collection · {page + 1}/{total_pages}\n\n' + '\n'.join(lines))
        previous = discord.ui.Button(label='Previous', style=discord.ButtonStyle.secondary, disabled=page <= 0)
        next_button = discord.ui.Button(label='Next', style=discord.ButtonStyle.primary, disabled=page >= total_pages - 1)
        previous.callback = self.previous
        next_button.callback = self.next
        self.add_item(discord.ui.Container(
            collection_text,
            button_row(previous, next_button),
            accent_color=0xA855F7,
        ))

    async def previous(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=CollectionView(self.rows, self.page - 1))

    async def next(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=CollectionView(self.rows, self.page + 1))


class InventoryView(discord.ui.LayoutView):
    def __init__(self, rows: list[dict], progress: dict, page: int = 0):
        super().__init__(timeout=300)
        self.rows = sorted(rows, key=lambda row: (row['weapon_parts']['rarity'], row['weapon_parts']['weapons']['name'], row['weapon_parts']['name']))
        self.progress = progress
        self.page = page
        weapon_groups = []
        current_group = None
        for row in self.rows:
            part = row['weapon_parts']
            weapon_key = (part['rarity'], part['weapon_id'])
            if not current_group or current_group['key'] != weapon_key:
                progress_value = progress.get(part.get('weapon_id'), (0, 0))
                current_group = {
                    'key': weapon_key,
                    'rarity': part['rarity'],
                    'name': part['weapons']['name'],
                    'progress': progress_value,
                    'parts': [],
                }
                weapon_groups.append(current_group)
            current_group['parts'].append(f'• {part["part_type"].title()} ×{row["quantity"]}')

        pages = []
        current_page = []
        current_rarity = None
        for group in weapon_groups:
            starts_new_rarity = current_rarity is not None and group['rarity'] != current_rarity
            if current_page and (starts_new_rarity or len(current_page) >= 5):
                pages.append(current_page)
                current_page = []
            current_page.append(group)
            current_rarity = group['rarity']
        if current_page:
            pages.append(current_page)
        pages = pages or [[]]
        selected = pages[min(page, len(pages) - 1)]

        lines = []
        selected_rarity = None
        for group in selected:
            if group['rarity'] != selected_rarity:
                if lines:
                    lines.append('')
                selected_rarity = group['rarity']
                lines.append(f'**{RARITY_NAMES[group["rarity"]].upper()}**')
            lines.append(f'**{group["name"]}** — {group["progress"][0]}/{group["progress"][1]} parts')
            lines.extend(group['parts'])
            lines.append('')
        inventory_text = discord.ui.TextDisplay(
            f'# Part Inventory · {len(weapon_groups)} weapons · Page {page + 1}/{len(pages)}\n\n'
            + '\n'.join(lines).rstrip()
        )
        previous = discord.ui.Button(label='Previous', style=discord.ButtonStyle.secondary, disabled=page <= 0)
        next_button = discord.ui.Button(label='Next', style=discord.ButtonStyle.primary, disabled=page >= len(pages) - 1)
        previous.callback = self.previous
        next_button.callback = self.next
        self.add_item(discord.ui.Container(
            inventory_text,
            button_row(previous, next_button),
            accent_color=0x22C55E,
        ))

    async def previous(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=InventoryView(self.rows, self.progress, self.page - 1))

    async def next(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=InventoryView(self.rows, self.progress, self.page + 1))


class SellView(OwnedView):
    def __init__(self, profile: dict, rows: list[dict], page: int = 0):
        super().__init__(owner_id=int(profile['discord_user_id']))
        self.profile = profile
        self.rows = rows
        self.page = page
        page_size = 25
        total_pages = max(1, (len(rows) + page_size - 1) // page_size)
        selected = rows[page * page_size:(page + 1) * page_size]
        content = '# Sell Duplicate Parts\n\nOnly duplicate copies are sellable. Your original collection copy is kept.\n\n'
        content += '\n'.join(f'**{row["weapon_parts"]["weapons"]["name"]} — {row["weapon_parts"]["name"]}** · Sellable: {row["quantity"] - 1}' for row in selected)
        options = [discord.SelectOption(label=f'{row["weapon_parts"]["weapons"]["name"]} — {row["weapon_parts"]["name"]}', value=row['part_id'], description=f'{row["quantity"] - 1} duplicate copies') for row in selected]
        select = discord.ui.Select(placeholder='Make a selection', options=options)
        select.callback = self.select_part
        previous = discord.ui.Button(label='Previous', style=discord.ButtonStyle.secondary, disabled=page <= 0)
        next_button = discord.ui.Button(label='Next', style=discord.ButtonStyle.primary, disabled=page >= total_pages - 1)
        previous.callback = self.previous
        next_button.callback = self.next
        self.add_item(discord.ui.Container(
            discord.ui.TextDisplay(f'{content}\n\nPage {page + 1}/{total_pages}'),
            discord.ui.ActionRow(select),
            button_row(previous, next_button),
            accent_color=0xEF4444,
        ))

    async def select_part(self, interaction: discord.Interaction):
        part_id = interaction.data['values'][0]
        row = next(row for row in self.rows if row['part_id'] == part_id)
        await interaction.response.edit_message(view=SellQuantityView(self.profile, row))

    async def previous(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=SellView(self.profile, self.rows, self.page - 1))

    async def next(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=SellView(self.profile, self.rows, self.page + 1))


class SellQuantityView(OwnedView):
    def __init__(self, profile: dict, row: dict):
        super().__init__(owner_id=int(profile['discord_user_id']))
        self.profile = profile
        self.row = row
        part = row['weapon_parts']
        maximum = row['quantity'] - 1
        buttons = []
        for quantity in (1, 5, 10, 100, 1000):
            button = discord.ui.Button(label=f'Sell {quantity:,}', style=discord.ButtonStyle.danger, disabled=quantity > maximum)
            button.custom_id = f'sell:{quantity}'
            button.callback = self.sell_part
            buttons.append(button)
        self.add_item(discord.ui.Container(
            discord.ui.TextDisplay(
                f'# Sell {part["weapons"]["name"]} — {part["name"]}\n\nSellable copies: **{maximum}**\nPrice per copy: **{part["sell_price"]:,} Credits**'
            ),
            button_row(*buttons),
            accent_color=0xEF4444,
        ))

    async def sell_part(self, interaction: discord.Interaction):
        quantity = int(interaction.data['custom_id'].split(':')[1])
        await interaction.response.defer(ephemeral=True)
        try:
            value, name = await run_db(game.sell, self.profile, self.row['part_id'], quantity)
            message = f'# Sale Complete\n\nSold **{name} ×{quantity:,}**.\nReceived **{value:,} Credits**.'
        except Exception as ex:
            message = f'# Sale Failed\n\n{ex}'
        await interaction.followup.edit_message(interaction.message.id, view=v2_view(message, color=0x22C55E))


class ProfileView(discord.ui.LayoutView):
    def __init__(self, profile: dict, stats: dict, assembled: list[dict], page: int = 0):
        super().__init__(timeout=300)
        self.profile = profile
        self.stats = stats
        self.assembled = assembled
        self.page = page
        total_pages = len(assembled) + 1
        if page == 0:
            keys = stats['keys']
            content = (f'# Profile: {profile["display_name"]}\n\n**Credits:** {profile["credits"]:,}\n'
                       f'**Level / XP:** {1 + profile["experience"] // 100} / {profile["experience"]:,}\n'
                       f'**Messages:** {profile["message_count"]:,}\n**Parts:** {stats["unique_parts"]} unique / {stats["total_parts"]} total\n'
                       f'**Assembled weapons:** {len(assembled)}\n**Keys:** Common {keys["green"]} · Epic {keys["purple"]} · Legendary {keys["orange"]}\n'
                       f'**Salvage Marks:** {int(profile.get("salvage_marks", 0)):,}\n\n'
                       'Use the Next button to view assembled weapons.')
            container = discord.ui.Container(discord.ui.TextDisplay(f'{content}\n\nPage 1/{total_pages}'), accent_color=0x5865F2)
        else:
            weapon = assembled[page - 1]['weapons']
            content = f'# Assembled Weapon · {page}/{len(assembled)}\n\n**{weapon["name"]}**\n**Status:** Fully assembled\n**Rarity:** {RARITY_NAMES.get(weapon["rarity"], "Unknown")}'
            container = discord.ui.Container(discord.ui.TextDisplay(content), discord.ui.Separator(), discord.ui.Section(discord.ui.TextDisplay('Weapon artwork'), accessory=discord.ui.Thumbnail(weapon['image_url'])), accent_color=RARITY_COLORS.get(weapon['rarity'], 0x5865F2))
        previous = discord.ui.Button(label='Previous', style=discord.ButtonStyle.secondary, disabled=page <= 0)
        next_button = discord.ui.Button(label='Next', style=discord.ButtonStyle.primary, disabled=page >= total_pages - 1)
        previous.callback = self.previous
        next_button.callback = self.next
        container.add_item(button_row(previous, next_button))
        self.add_item(container)

    async def previous(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=ProfileView(self.profile, self.stats, self.assembled, self.page - 1))

    async def next(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=ProfileView(self.profile, self.stats, self.assembled, self.page + 1))


async def profile_for(interaction: discord.Interaction, user: discord.Member | discord.User | None = None):
    target = user or interaction.user
    avatar = str(target.display_avatar.url) if target.display_avatar else None
    return await run_db(game.ensure_profile, str(interaction.guild_id), str(target.id), target.display_name, avatar)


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

    guild_settings = await cached_guild_settings(str(message.guild.id))
    if not guild_settings.get('enabled', True):
        return
    profile = await run_db(
        game.ensure_profile,
        str(message.guild.id),
        str(message.author.id),
        message.author.display_name,
        str(message.author.display_avatar.url),
    )
    drop_every = int(guild_settings.get('messages_per_drop') or settings.drop_every_messages)
    _, reached = await run_db(game.count_message, profile['id'], drop_every)
    if not reached:
        return

    part = await run_db(game.choose_part)
    quantity = await run_db(game.grant_part, profile, part)
    drop_channel_id = guild_settings.get('drop_channel_id')
    if not drop_channel_id:
        logging.warning('No drop channel configured for guild %s; drop was saved but not announced', message.guild.id)
        return

    drop_channel = message.guild.get_channel(int(drop_channel_id))
    if not isinstance(drop_channel, discord.TextChannel):
        logging.warning('Configured drop channel %s is unavailable in guild %s', drop_channel_id, message.guild.id)
        return

    weapon = part['weapons']
    owned_parts, total_parts = await run_db(game.collection_progress, profile['id'], part['weapon_id'])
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
    await run_db(game.set_drop_channel, str(interaction.guild.id), str(channel.id))
    invalidate_guild_settings(str(interaction.guild.id))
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
    await run_db(game.set_drop_rate, str(interaction.guild.id), messages)
    invalidate_guild_settings(str(interaction.guild.id))
    await interaction.followup.send(f'Drop rate updated: one drop every **{messages} messages**.', ephemeral=True)


@tree.command(name='set-drops-enabled', description='Enable or disable drops in this server')
@app_commands.describe(enabled='Whether message counting and drops are enabled')
async def set_drops_enabled(interaction: discord.Interaction, enabled: bool):
    if not admin_only(interaction):
        return await interaction.response.send_message('This admin command is restricted to the configured game administrator.', ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    await run_db(game.set_enabled, str(interaction.guild.id), enabled)
    invalidate_guild_settings(str(interaction.guild.id))
    await interaction.followup.send(f'Drops are now **{"enabled" if enabled else "disabled"}**.', ephemeral=True)


@tree.command(name='game-settings', description='View game settings for this server')
async def game_settings(interaction: discord.Interaction):
    if not interaction.guild:
        return await interaction.response.send_message('This command can only be used in a server.', ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    values = await run_db(game.guild_settings, str(interaction.guild.id))
    channel = f'<#{values["drop_channel_id"]}>' if values.get('drop_channel_id') else 'Not configured'
    await interaction.followup.send(
        f'**Drops:** {"Enabled" if values.get("enabled", True) else "Disabled"}\n'
        f'**Messages per drop:** {values.get("messages_per_drop", settings.drop_every_messages)}\n'
        f'**Announcement channel:** {channel}', ephemeral=True,
    )


def admin_only(interaction: discord.Interaction) -> bool:
    return bool(interaction.guild) and is_game_admin(interaction)


async def admin_target_profile(interaction: discord.Interaction, user: discord.Member | discord.User):
    return await run_db(
        game.ensure_profile,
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
    balance = await run_db(game.admin_add_credits, profile, amount)
    await interaction.followup.send(
        f'Added **{amount:,} Credits** to {user.mention}. New balance: **{balance:,} Credits**.',
        ephemeral=True,
    )


@tree.command(name='admin-give-key', description='Admin: give keys to a player')
@app_commands.describe(user='The player to receive keys', color='green, purple, or orange', quantity='Number of keys')
@app_commands.choices(color=[
    app_commands.Choice(name='Common Key (Green)', value='green'),
    app_commands.Choice(name='Epic Key (Purple)', value='purple'),
    app_commands.Choice(name='Legendary Key (Orange)', value='orange'),
])
async def admin_give_key(interaction: discord.Interaction, user: discord.Member, color: app_commands.Choice[str], quantity: app_commands.Range[int, 1, 100]):
    if not admin_only(interaction):
        return await interaction.response.send_message('This admin command is restricted to the configured game administrator.', ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    profile = await admin_target_profile(interaction, user)
    new_quantity = await run_db(game.admin_give_key, profile, color.value, quantity)
    await interaction.followup.send(
        f'Gave **{color.name} ×{quantity}** to {user.mention}. New total: **{new_quantity}**.',
        ephemeral=True,
    )


async def admin_part_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    if not admin_only(interaction):
        return []
    choices = []
    for row in (await run_db(game.all_parts, current))[:25]:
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
        part, new_quantity = await run_db(game.admin_give_part, profile, part_id, quantity)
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
    await run_db(game.admin_reset_player, profile)
    await interaction.followup.send(f'Reset game progress for {user.mention}. Starting credits restored to 500.', ephemeral=True)


@tree.command(name='admin-view-player', description='Admin: view a player game summary')
@app_commands.describe(user='The player to inspect')
async def admin_view_player(interaction: discord.Interaction, user: discord.Member):
    if not admin_only(interaction):
        return await interaction.response.send_message('This admin command is restricted to the configured game administrator.', ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    profile = await admin_target_profile(interaction, user)
    summary = await run_db(game.admin_player_summary, profile)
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
        f'**Keys:** Common {keys["green"]} · Epic {keys["purple"]} · Legendary {keys["orange"]}'
    )
    await interaction.followup.send(view=v2_view(content, color=0xEF4444), ephemeral=True)


@tree.command(name='admin-market-audit', description='Admin: inspect Marketplace economy totals for this server')
async def admin_market_audit(interaction: discord.Interaction):
    if not admin_only(interaction):
        return await interaction.response.send_message('This admin command is restricted to the configured game administrator.', ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    audit = await run_db(game.marketplace_audit, str(interaction.guild.id))
    content = (
        '# Marketplace Economy Audit\n\n'
        f'**Players:** {audit["players"]:,}\n'
        f'**Salvage Marks held:** {audit["salvage_marks"]:,}\n\n'
        f'**Active listings:** {audit["active_listings"]:,}\n'
        f'**Loot listed:** {audit["listed_quantity"]:,}\n'
        f'**Value of active listings:** {audit["listed_value"]:,} Salvage Marks\n\n'
        f'**Completed player trades:** {audit["trades"]:,}\n'
        f'**Gross sales:** {audit["gross_sales"]:,} Salvage Marks\n'
        f'**Seller tax collected:** {audit["tax_collected"]:,} Salvage Marks\n'
        f'**Seller net paid:** {audit["seller_net"]:,} Salvage Marks\n\n'
        'This audit reads current Marketplace and profile totals only. It does not create Ledger records.'
    )
    await interaction.followup.send(view=v2_view(content, color=0xEF4444), ephemeral=True)


@tree.command(name='profile', description='View a profile and collection progress')
@app_commands.describe(user='The player to view')
async def profile(interaction: discord.Interaction, user: discord.Member | None = None):
    if not interaction.guild:
        return await interaction.response.send_message('This command can only be used in a server.', ephemeral=True)
    await interaction.response.defer()
    p = await profile_for(interaction, user)
    stats = await run_db(game.profile_stats, p)
    assembled = await run_db(game.sync_assembled_weapons, p['id'])
    await interaction.followup.send(view=ProfileView(p, stats, assembled))


@tree.command(name='inventory', description='View collected weapon parts')
async def inventory(interaction: discord.Interaction):
    await interaction.response.defer()
    p = await profile_for(interaction)
    rows = await run_db(game.inventory, p['id'])
    if not rows:
        return await interaction.followup.send(
            f'Your inventory is empty. Send {settings.drop_every_messages} messages to receive your first drop.',
            ephemeral=True,
        )
    progress = await run_db(game.inventory_progress, p['id'], rows)
    await interaction.followup.send(view=InventoryView(rows, progress))


@tree.command(name='help', description='Learn how to play Lost In Extraction')
async def help_command(interaction: discord.Interaction):
    content = (
        '# Lost In Extraction · How to Play\n\n'
        'Send messages in the community to progress toward a random weapon-part drop. Duplicate parts are kept and can be sold.\n\n'
        '**Player commands**\n'
        '`/profile` · View credits, level, XP, keys, and progress.\n'
        '`/inventory` · View all collected parts grouped by weapon in one page.\n'
        '`/collection` · View every weapon grouped by rarity with Previous/Next buttons.\n'
        '`/leaderboard` · See the community rankings.\n'
        '`/daily` · Claim one daily reward.\n'
        '`/shop` · Select a key and purchase quantity with buttons.\n'
        '`/buy` · Purchase a selected key quantity.\n'
        '`/extraction` · Enter a zone with an assembled weapon and search for Loot.\n'
        '`/loot` · View Loot collected from successful extraction runs.\n'
        '`/extraction-history` · View recent Extraction results and entry fees.\n'
        '`/market` · Buy, sell, list, and manage Loot using Salvage Marks.\n'
        '`/open-key` · Select a key and open 1, 5, 10, 100, or 1,000 boxes.\n'
        '`/sell` · Select duplicate parts and sell them with buttons.\n'
        '`/assemble` · Assemble every weapon with all six unique parts.\n\n'
        '**Drop rule**\n'
        f'Every {settings.drop_every_messages} human messages count toward a drop. Drops are announced in the configured drop channel.'
    )
    await interaction.response.send_message(view=v2_view(content, color=0x5865F2))


@tree.command(name='collection', description='View weapon collection completion')
async def collection(interaction: discord.Interaction):
    await interaction.response.defer()
    p = await profile_for(interaction)
    rows = await run_db(game.collection, p['id'])
    await interaction.followup.send(view=CollectionView(rows))


@tree.command(name='leaderboard', description='View community game rankings')
@app_commands.describe(kind='Ranking category', page='Leaderboard page number')
@app_commands.choices(kind=[
    app_commands.Choice(name='Drops', value='drops'),
    app_commands.Choice(name='Messages', value='messages'),
    app_commands.Choice(name='Credits', value='credits'),
    app_commands.Choice(name='Unique Collected Parts', value='collection'),
])
async def leaderboard(interaction: discord.Interaction, kind: app_commands.Choice[str] = None, page: app_commands.Range[int, 1, 10] = 1):
    if not interaction.guild:
        return await interaction.response.send_message('This command can only be used in a server.', ephemeral=True)
    await interaction.response.defer()
    category = kind.value if kind else 'drops'
    rows = await run_db(game.leaderboard, str(interaction.guild.id), category, limit=10, offset=(page - 1) * 10)
    if not rows:
        return await interaction.followup.send('There are no ranked players yet.', ephemeral=True)
    labels = {'drops': 'Drops', 'messages': 'Messages', 'credits': 'Credits', 'collection': 'Unique Collected Parts'}
    lines = [f'**{index}.** {row["display_name"]} — **{row["_score"]:,}** {labels[category]}' for index, row in enumerate(rows, start=((page - 1) * 10) + 1)]
    await interaction.followup.send(view=v2_view(f'# Leaderboard · {labels[category]} · Page {page}\n\n' + '\n'.join(lines), color=0xF59E0B))


@tree.command(name='daily', description='Claim your daily reward')
async def daily(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    p = await profile_for(interaction)
    try:
        reward = await run_db(game.daily_reward, p['id'])
    except Exception as ex:
        if 'already claimed' in str(ex).lower():
            return await interaction.followup.send('You have already claimed today\'s reward. Come back tomorrow.', ephemeral=True)
        raise
    await run_db(game.level_reward, p['id'])
    await interaction.followup.send(
        f'**Daily reward claimed!** Day streak: **{reward["daily_streak"]}**\n'
        f'Received **{reward["credits_reward"]:,} Credits**, **{KEY_LABELS[reward["key_color"]]} ×{reward["key_amount"]}**, and **{reward["xp_reward"]} XP**.',
        ephemeral=True,
    )


@tree.command(name='shop', description='View the key shop and prices')
async def shop(interaction: discord.Interaction):
    if not interaction.guild:
        return await interaction.response.send_message('This command can only be used in a server.', ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    profile = await profile_for(interaction)
    await interaction.followup.send(view=ShopView(profile), ephemeral=True)


@tree.command(name='buy', description='Buy keys from the shop')
@app_commands.describe(color='green, purple, or orange', quantity='quantity')
@app_commands.choices(color=[
    app_commands.Choice(name='Common Key (Green)', value='green'),
    app_commands.Choice(name='Epic Key (Purple)', value='purple'),
    app_commands.Choice(name='Legendary Key (Orange)', value='orange'),
])
async def buy(interaction: discord.Interaction, color: app_commands.Choice[str], quantity: app_commands.Range[int, 1, 1000] = 1):
    if not interaction.guild:
        return await interaction.response.send_message('This command can only be used in a server.', ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    p = await profile_for(interaction)
    try:
        total = await run_db(game.buy_key, p, color.value, quantity)
        balance = await run_db(game.profile_balance, p['id'])
        keys = (await run_db(game.keys, p['id']))[color.value]
    except Exception as ex:
        return await interaction.followup.send(str(ex), ephemeral=True)
    content = f'# Purchase Complete\n\nBought **{KEY_LABELS[color.value]} ×{quantity:,}**.\nSpent **{total:,} Credits**.\n**Keys owned:** {keys:,}\n**Credits remaining:** {balance:,}'
    await interaction.followup.send(view=v2_view(content, color=0x22C55E))


@tree.command(name='extraction', description='Enter an extraction zone with an assembled weapon')
async def extraction(interaction: discord.Interaction):
    if not interaction.guild:
        return await interaction.response.send_message('This command can only be used in a server.', ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    profile = await profile_for(interaction)
    zones = await run_db(game.extraction_zones)
    weapons = await run_db(game.assembled_for_extraction, profile['id'])
    daily_count = await run_db(game.daily_extraction_count, profile['id'])
    if not weapons:
        return await interaction.followup.send(
            view=v2_view(
                '# Extraction Unavailable\n\n'
                'You need at least one fully assembled weapon before entering an extraction zone.\n'
                'Collect all six unique parts of a weapon, then use `/assemble`.',
                color=0xEF4444,
            ),
            ephemeral=True,
        )
    if not zones:
        return await interaction.followup.send(
            view=v2_view('# Extraction Unavailable\n\nNo extraction zones are configured yet.', color=0xEF4444),
            ephemeral=True,
        )
    await interaction.followup.send(view=ExtractionView(profile, zones, weapons, daily_count=daily_count), ephemeral=True)


@tree.command(name='loot', description='View Loot collected from extraction runs')
async def loot(interaction: discord.Interaction):
    if not interaction.guild:
        return await interaction.response.send_message('This command can only be used in a server.', ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    profile = await profile_for(interaction)
    rows = await run_db(game.loot_inventory, profile['id'])
    if not rows:
        return await interaction.followup.send(
            view=v2_view('# Loot Inventory\n\nYou have not extracted any Loot yet. Use `/extraction` to begin.', color=0xF97316),
            ephemeral=True,
        )
    lines = ['# Loot Inventory\n']
    current_rarity = None
    for row in sorted(rows, key=lambda item: ((item.get('loot_items') or {}).get('rarity', 1), (item.get('loot_items') or {}).get('display_name', ''))):
        item = row.get('loot_items') or {}
        rarity = item.get('rarity', 1)
        if rarity != current_rarity:
            if current_rarity is not None:
                lines.append('')
            current_rarity = rarity
            lines.append(f'**{RARITY_NAMES.get(rarity, "Unknown").upper()}**')
        lines.append(f'• **{item.get("display_name", "Unknown Loot")}** ×{int(row["quantity"]):,} · Value {int(item.get("loot_value", 0)):,} Credits')
    await interaction.followup.send(view=v2_view('\n'.join(lines), color=0xF97316), ephemeral=True)


@tree.command(name='market', description='Buy and sell Loot using Salvage Marks')
async def market(interaction: discord.Interaction):
    if not interaction.guild:
        return await interaction.response.send_message('This command can only be used in a server.', ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    profile = await profile_for(interaction)
    balance = await run_db(game.salvage_balance, profile['id'])
    await interaction.followup.send(view=MarketView(profile, balance), ephemeral=True)


@tree.command(name='extraction-history', description='View your recent extraction runs')
async def extraction_history(interaction: discord.Interaction):
    if not interaction.guild:
        return await interaction.response.send_message('This command can only be used in a server.', ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    profile = await profile_for(interaction)
    rows = await run_db(game.extraction_history, profile['id'])
    await interaction.followup.send(view=ExtractionHistoryView(profile, rows), ephemeral=True)


@tree.command(name='open-key', description='Use a key to open a random part box')
async def open_key(interaction: discord.Interaction):
    if not interaction.guild:
        return await interaction.response.send_message('This command can only be used in a server.', ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    p = await profile_for(interaction)
    keys = await run_db(game.keys, p['id'])
    await interaction.followup.send(view=OpenKeyView(p, keys), ephemeral=True)


async def part_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    if not interaction.guild:
        return []
    profile = await run_db(
        game.ensure_profile,
        str(interaction.guild.id),
        str(interaction.user.id),
        interaction.user.display_name,
        str(interaction.user.display_avatar.url),
    )
    rows = await run_db(game.inventory, profile['id'])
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
async def sell(interaction: discord.Interaction):
    if not interaction.guild:
        return await interaction.response.send_message('This command can only be used in a server.', ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    p = await profile_for(interaction)
    rows = await run_db(game.sellable_inventory, p['id'])
    if not rows:
        return await interaction.followup.send(view=v2_view('# Nothing to Sell\n\nYou have no duplicate weapon parts available for sale.', color=0xEF4444))
    await interaction.followup.send(view=SellView(p, rows), ephemeral=True)


@tree.command(name='assemble', description='Assemble every weapon for which you have all six parts')
async def assemble(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    p = await profile_for(interaction)
    assembled = await run_db(game.sync_assembled_weapons, p['id'])
    if not assembled:
        return await interaction.followup.send('No weapon is ready to assemble yet. Collect all six unique parts of a weapon first.', ephemeral=True)
    await interaction.followup.send(f'You have **{len(assembled)} assembled weapon(s)**. Use `/profile` and press **Next** to view them with artwork.', ephemeral=True)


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
