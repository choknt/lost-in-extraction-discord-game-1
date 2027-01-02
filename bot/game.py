import random
from collections import defaultdict
from datetime import datetime, timezone
from uuid import UUID
from supabase import Client

PART_TYPES = ('barrel', 'frame', 'bolt', 'magazine', 'stock', 'sight')
RARITY_NAMES = {1: 'Common', 2: 'Uncommon', 3: 'Rare', 4: 'Epic', 5: 'Legendary'}
RARITY_COLORS = {1: 0x9CA3AF, 2: 0x22C55E, 3: 0x3B82F6, 4: 0xA855F7, 5: 0xF97316}
KEY_PRICES = {'green': 500, 'purple': 1500, 'orange': 4000}
KEY_LABELS = {'green': 'Common Key', 'purple': 'Epic Key', 'orange': 'Legendary Key'}
KEY_RARITIES = {'green': 1, 'purple': 4, 'orange': 5}
KEY_LOOT_DESCRIPTIONS = {
    'green': 'Common–Rare loot pool',
    'purple': 'Uncommon–Epic loot pool',
    'orange': 'Rare–Legendary loot pool',
}
EXTRACTION_ZONES = ('safehouse', 'industrial', 'military', 'underground_lab', 'black_site')
EXTRACTION_DAILY_LIMIT = 10

class GameService:
    def __init__(self, db: Client, cloudinary_url, drop_every: int = 20):
        self.db = db
        self.cloudinary_url = cloudinary_url
        self.drop_every = drop_every

    def ensure_profile(self, guild_id: str, user_id: str, display_name: str, avatar_url: str | None = None):
        row = self.db.table('player_profiles').upsert({
            'guild_id': guild_id, 'discord_user_id': user_id,
            'display_name': display_name, 'avatar_url': avatar_url,
        }, on_conflict='guild_id,discord_user_id').execute().data
        profile = row[0]
        self.db.table('player_keys').upsert({'player_id': profile['id']}, on_conflict='player_id').execute()
        return profile

    def count_message(self, profile_id: str, drop_every: int | None = None):
        threshold = drop_every or self.drop_every
        result = self.db.rpc('increment_message_count', {
            'p_profile_id': profile_id,
            'p_drop_every': threshold,
        }).execute().data
        item = result[0] if result else {'new_count': 0, 'reached_drop': False}
        return int(item['new_count']), bool(item['reached_drop'])

    def guild_settings(self, guild_id: str):
        result = (self.db.table('guild_settings')
                  .select('guild_id,drop_channel_id,messages_per_drop,enabled')
                  .eq('guild_id', guild_id)
                  .maybe_single()
                  .execute())
        return result.data if result and result.data else {
            'guild_id': guild_id,
            'drop_channel_id': None,
            'messages_per_drop': self.drop_every,
            'enabled': True,
        }

    def set_drop_channel(self, guild_id: str, channel_id: str):
        return (self.db.table('guild_settings').upsert({
            'guild_id': guild_id,
            'drop_channel_id': channel_id,
        }, on_conflict='guild_id').execute().data)

    def set_drop_rate(self, guild_id: str, messages_per_drop: int):
        return (self.db.table('guild_settings').upsert({
            'guild_id': guild_id,
            'messages_per_drop': messages_per_drop,
        }, on_conflict='guild_id').execute().data)

    def set_enabled(self, guild_id: str, enabled: bool):
        return (self.db.table('guild_settings').upsert({
            'guild_id': guild_id,
            'enabled': enabled,
        }, on_conflict='guild_id').execute().data)

    def admin_add_credits(self, profile: dict, amount: int):
        new_balance = int(profile['credits']) + amount
        self.db.table('player_profiles').update({'credits': new_balance}).eq('id', profile['id']).execute()
        self.db.table('game_transactions').insert({
            'guild_id': profile['guild_id'],
            'discord_user_id': profile['discord_user_id'],
            'transaction_type': 'admin_add_credits',
            'quantity': 1,
            'credits_delta': amount,
            'metadata': {'admin_action': True},
        }).execute()
        return new_balance

    def admin_give_key(self, profile: dict, color: str, quantity: int):
        if color not in KEY_LABELS:
            raise ValueError('Invalid key color')
        keys = self.keys(profile['id'])
        new_quantity = keys[color] + quantity
        self.db.table('player_keys').update({color: new_quantity}).eq('player_id', profile['id']).execute()
        self.db.table('game_transactions').insert({
            'guild_id': profile['guild_id'],
            'discord_user_id': profile['discord_user_id'],
            'transaction_type': 'admin_give_key',
            'item_slug': color,
            'quantity': quantity,
            'metadata': {'admin_action': True},
        }).execute()
        return new_quantity

    def all_parts(self, search: str = ''):
        query = (self.db.table('weapon_parts')
                 .select('id,name,part_type,rarity,weapons(name)')
                 .order('name'))
        rows = query.execute().data
        search_lower = search.lower().strip()
        if search_lower:
            rows = [row for row in rows if search_lower in f'{row["weapons"]["name"]} {row["name"]}'.lower()]
        return rows

    def admin_give_part(self, profile: dict, part_id: str, quantity: int):
        part_result = (self.db.table('weapon_parts')
                       .select('id,name,part_type,rarity,weapons(name,slug)')
                       .eq('id', part_id)
                       .maybe_single()
                       .execute())
        part = part_result.data if part_result else None
        if not part:
            raise ValueError('Weapon part not found')
        current = (self.db.table('player_parts').select('quantity')
                   .eq('player_id', profile['id']).eq('part_id', part_id).execute().data)
        new_quantity = (current[0]['quantity'] if current else 0) + quantity
        self.db.table('player_parts').upsert({
            'player_id': profile['id'], 'part_id': part_id, 'quantity': new_quantity,
        }, on_conflict='player_id,part_id').execute()
        self.db.table('game_transactions').insert({
            'guild_id': profile['guild_id'],
            'discord_user_id': profile['discord_user_id'],
            'transaction_type': 'admin_give_part',
            'item_slug': part['weapons']['slug'],
            'quantity': quantity,
            'metadata': {'admin_action': True, 'part_id': part_id},
        }).execute()
        return part, new_quantity

    def admin_reset_player(self, profile: dict):
        self.db.table('player_parts').delete().eq('player_id', profile['id']).execute()
        self.db.table('assembled_weapons').delete().eq('player_id', profile['id']).execute()
        self.db.table('player_keys').upsert({
            'player_id': profile['id'], 'green': 0, 'purple': 0, 'orange': 0,
        }, on_conflict='player_id').execute()
        reset_values = {
            'credits': 500,
            'message_count': 0,
            'total_drops': 0,
            'total_boxes_opened': 0,
            'experience': 0,
            'daily_claimed_at': None,
            'daily_streak': 0,
            'last_level_reward': 0,
        }
        self.db.table('player_profiles').update(reset_values).eq('id', profile['id']).execute()
        self.db.table('game_transactions').insert({
            'guild_id': profile['guild_id'],
            'discord_user_id': profile['discord_user_id'],
            'transaction_type': 'admin_reset_player',
            'metadata': {'admin_action': True},
        }).execute()

    def admin_player_summary(self, profile: dict):
        stats = self.profile_stats(profile)
        return {
            'display_name': profile['display_name'],
            'discord_user_id': profile['discord_user_id'],
            'credits': profile['credits'],
            'message_count': profile['message_count'],
            'total_drops': profile['total_drops'],
            'total_boxes_opened': profile['total_boxes_opened'],
            'experience': profile['experience'],
            'unique_parts': stats['unique_parts'],
            'total_parts': stats['total_parts'],
            'keys': stats['keys'],
        }

    def choose_part(self, rarity: int | None = None):
        weights = [1] * 55 + [2] * 25 + [3] * 13 + [4] * 6 + [5] * 1
        requested_rarity = rarity if rarity is not None else random.choice(weights)
        def parts_for(selected_rarity: int):
            return (self.db.table('weapon_parts')
                    .select('*, weapons(name,slug,rarity,image_url)')
                    .eq('rarity', selected_rarity)
                    .execute().data)

        parts = parts_for(requested_rarity)
        if not parts:
            available_rows = self.db.table('weapon_parts').select('rarity').execute().data
            available = sorted({int(row['rarity']) for row in available_rows})
            if not available:
                raise ValueError('No weapon parts are configured')
            fallback = min(available, key=lambda value: (abs(value - requested_rarity), value > requested_rarity))
            parts = parts_for(fallback)
        if not parts:
            raise ValueError('No weapon parts are configured')
        return random.choice(parts)

    def grant_part(self, profile: dict, part: dict):
        result = self.db.rpc('grant_part_transaction', {
            'p_profile_id': profile['id'],
            'p_part_id': part['id'],
        }).execute().data
        if not result:
            raise ValueError('Unable to grant weapon part')
        quantity = int(result[0]['new_part_quantity'])
        if quantity == 1:
            self.sync_assembled_weapons(profile['id'])
        return quantity

    def inventory(self, profile_id: str):
        return self.db.table('player_parts').select('part_id,quantity, weapon_parts(id,weapon_id,name,part_type,rarity,sell_price,weapons(name,slug))').eq('player_id', profile_id).gt('quantity', 0).order('quantity', desc=True).execute().data

    def collection_progress(self, profile_id: str, weapon_id: str):
        """Return unique owned parts / total parts for one weapon."""
        all_parts = (self.db.table('weapon_parts')
                     .select('id')
                     .eq('weapon_id', weapon_id)
                     .execute().data)
        part_ids = [row['id'] for row in all_parts]
        if not part_ids:
            return 0, 0
        owned = (self.db.table('player_parts')
                 .select('part_id')
                 .eq('player_id', profile_id)
                 .in_('part_id', part_ids)
                 .gt('quantity', 0)
                 .execute().data)
        return len({row['part_id'] for row in owned}), len(part_ids)

    def inventory_progress(self, profile_id: str, rows: list[dict]):
        """Build progress values for inventory rows, grouped by weapon."""
        progress = {}
        for row in rows:
            part = row.get('weapon_parts') or {}
            weapon_id = part.get('weapon_id')
            if weapon_id and weapon_id not in progress:
                progress[weapon_id] = self.collection_progress(profile_id, weapon_id)
        return progress

    def keys(self, profile_id: str):
        rows = self.db.table('player_keys').select('green,purple,orange').eq('player_id', profile_id).execute().data
        return rows[0] if rows else {'green': 0, 'purple': 0, 'orange': 0}

    def profile_balance(self, profile_id: str):
        row = self.db.table('player_profiles').select('credits').eq('id', profile_id).maybe_single().execute()
        return int(row.data['credits']) if row and row.data else 0

    def profile_stats(self, profile: dict):
        parts = self.inventory(profile['id'])
        unique = sum(1 for row in parts if row['quantity'] > 0)
        total = sum(row['quantity'] for row in parts)
        weapon_ids = {row['weapon_parts']['weapons']['slug'] for row in parts if row['quantity'] > 0}
        all_weapons = self.db.table('weapons').select('slug').execute().data
        return {'unique_parts': unique, 'total_parts': total, 'weapons_with_parts': len(weapon_ids), 'total_weapons': len(all_weapons), 'keys': self.keys(profile['id'])}

    def collection(self, profile_id: str):
        weapons = self.db.table('weapons').select('id,name,slug,rarity').order('name').execute().data
        parts = self.db.table('weapon_parts').select('id,weapon_id').execute().data
        owned_rows = self.db.table('player_parts').select('part_id,quantity').eq('player_id', profile_id).gt('quantity', 0).execute().data
        owned_ids = {row['part_id'] for row in owned_rows}
        totals = defaultdict(int)
        owned = defaultdict(int)
        for part in parts:
            totals[part['weapon_id']] += 1
            if part['id'] in owned_ids:
                owned[part['weapon_id']] += 1
        return [{
            'id': weapon['id'], 'name': weapon['name'], 'rarity': weapon['rarity'],
            'owned': owned[weapon['id']], 'total': totals[weapon['id']],
            'completed': totals[weapon['id']] > 0 and owned[weapon['id']] >= totals[weapon['id']],
        } for weapon in weapons]

    def sync_assembled_weapons(self, profile_id: str):
        parts = self.db.table('weapon_parts').select('id,weapon_id').execute().data
        owned_rows = self.db.table('player_parts').select('part_id,quantity').eq('player_id', profile_id).gt('quantity', 0).execute().data
        owned_ids = {row['part_id'] for row in owned_rows}
        weapon_parts = defaultdict(list)
        for part in parts:
            weapon_parts[part['weapon_id']].append(part['id'])
        completed = [weapon_id for weapon_id, part_ids in weapon_parts.items() if set(part_ids).issubset(owned_ids)]
        if completed:
            self.db.table('assembled_weapons').upsert(
                [{'player_id': profile_id, 'weapon_id': weapon_id} for weapon_id in completed],
                on_conflict='player_id,weapon_id',
            ).execute()
        return (self.db.table('assembled_weapons')
                .select('weapon_id,assembled_at,weapons(name,slug,rarity,image_url)')
                .eq('player_id', profile_id)
                .order('assembled_at')
                .execute().data)

    def sellable_inventory(self, profile_id: str):
        rows = self.inventory(profile_id)
        return [row for row in rows if int(row['quantity']) > 1]

    def leaderboard(self, guild_id: str, kind: str, limit: int = 10, offset: int = 0):
        if kind == 'collection':
            rows = self.db.rpc('collection_leaderboard', {
                'p_guild_id': guild_id,
                'p_limit': limit,
                'p_offset': offset,
            }).execute().data or []
            return [{**row, '_score': int(row['unique_parts'])} for row in rows]
        fields = {
            'messages': 'message_count', 'drops': 'total_drops', 'credits': 'credits',
        }
        field = fields.get(kind, 'total_drops')
        rows = (self.db.table('player_profiles')
                .select('id,display_name,discord_user_id,credits,message_count,total_drops,experience')
                .eq('guild_id', guild_id)
                .order(field, desc=True)
                .range(offset, offset + limit - 1)
                .execute().data)
        return [{**row, '_score': row[field]} for row in rows]

    def daily_reward(self, profile_id: str):
        result = self.db.rpc('claim_daily_reward', {'p_profile_id': profile_id}).execute().data
        return result[0] if result else None

    def level_reward(self, profile_id: str):
        result = self.db.rpc('claim_level_reward', {'p_profile_id': profile_id}).execute().data
        return result[0] if result else None

    def sell(self, profile: dict, part_id: str, quantity: int):
        try:
            UUID(part_id)
        except (ValueError, TypeError):
            raise ValueError('Please choose a part from the list')

        result = self.db.rpc('sell_part_transaction', {
            'p_profile_id': profile['id'], 'p_part_id': part_id, 'p_quantity': quantity,
        }).execute().data
        if not result:
            raise ValueError('Unable to sell this part')
        row = result[0]
        return int(row['credits_received']), row['part_name']

    def buy_key(self, profile: dict, color: str, quantity: int):
        if color not in KEY_PRICES: raise ValueError('Invalid key color')
        result = self.db.rpc('buy_key_transaction', {
            'p_profile_id': profile['id'], 'p_color': color, 'p_quantity': quantity,
        }).execute().data
        if not result:
            raise ValueError('Unable to complete purchase')
        return int(result[0]['total_cost'])

    def open_key(self, profile: dict, color: str):
        if color not in KEY_PRICES: raise ValueError('Invalid key color')
        part = self.choose_part(KEY_RARITIES[color])
        result = self.db.rpc('open_key_transaction', {
            'p_profile_id': profile['id'], 'p_color': color, 'p_part_id': part['id'],
        }).execute().data
        if not result:
            raise ValueError(f'You do not have a {KEY_LABELS[color]}')
        return part, int(result[0]['new_part_quantity'])

    def open_keys_batch(self, profile: dict, color: str, quantity: int):
        if color not in KEY_RARITIES: raise ValueError('Invalid key color')
        result = self.db.rpc('open_keys_batch', {
            'p_profile_id': profile['id'], 'p_color': color,
            'p_quantity': quantity, 'p_rarity': KEY_RARITIES[color],
        }).execute().data
        if not result:
            raise ValueError(f'Not enough {KEY_LABELS[color]}s')
        raw_rewards = result[0].get('rewards') or []
        ids = list({row['part_id'] for row in raw_rewards})
        parts = self.db.table('weapon_parts').select('id,name,part_type,rarity,weapons(name,slug,image_url)').in_('id', ids).execute().data
        by_id = {row['id']: row for row in parts}
        counts = defaultdict(int)
        for row in raw_rewards:
            counts[row['part_id']] += 1
        rewards = [{**by_id[part_id], 'quantity_opened': count} for part_id, count in counts.items() if part_id in by_id]
        self.sync_assembled_weapons(profile['id'])
        return int(result[0]['new_key_quantity']), rewards

    def extraction_zones(self):
        return (self.db.table('extraction_zones')
                .select('slug,display_name,description,entry_fee,success_percent,min_rarity,max_rarity')
                .eq('active', True)
                .order('entry_fee')
                .execute().data)

    def daily_extraction_count(self, profile_id: str):
        start_of_day = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        result = (self.db.table('extraction_runs')
                  .select('id', count='exact')
                  .eq('player_id', profile_id)
                  .gte('created_at', start_of_day)
                  .execute())
        return int(result.count or 0)

    def assembled_for_extraction(self, profile_id: str):
        return (self.db.table('assembled_weapons')
                .select('weapon_id,assembled_at,weapons(id,name,slug,rarity,image_url)')
                .eq('player_id', profile_id)
                .order('assembled_at')
                .execute().data)

    def run_extraction(self, profile: dict, weapon_id: str, zone_slug: str):
        if zone_slug not in EXTRACTION_ZONES:
            raise ValueError('Invalid extraction zone')
        try:
            UUID(weapon_id)
        except (ValueError, TypeError):
            raise ValueError('Please choose one of your assembled weapons')
        result = self.db.rpc('run_extraction', {
            'p_profile_id': profile['id'],
            'p_weapon_id': weapon_id,
            'p_zone_slug': zone_slug,
        }).execute().data
        if not result:
            raise ValueError('Extraction did not return a result')
        return result[0]

    def loot_inventory(self, profile_id: str):
        self.expire_due_listings()
        return (self.db.table('player_loot')
                .select('loot_id,quantity,loot_items(slug,display_name,rarity,loot_value,icon_url)')
                .eq('player_id', profile_id)
                .gt('quantity', 0)
                .order('quantity', desc=True)
                .execute().data)

    def extraction_history(self, profile_id: str, limit: int = 50):
        return (self.db.table('extraction_runs')
                .select('zone_slug,entry_fee,success,loot_quantity,created_at,weapons(name),loot_items(display_name,rarity)')
                .eq('player_id', profile_id)
                .order('created_at', desc=True)
                .limit(limit)
                .execute().data)

    def salvage_balance(self, profile_id: str):
        row = (self.db.table('player_profiles').select('salvage_marks')
               .eq('id', profile_id).maybe_single().execute())
        return int(row.data['salvage_marks']) if row and row.data else 0

    def market_inventory(self, profile_id: str):
        self.expire_due_listings()
        return (self.db.table('player_loot')
                .select('loot_id,quantity,loot_items(slug,display_name,rarity,loot_value,icon_url)')
                .eq('player_id', profile_id).gt('quantity', 0)
                .order('quantity', desc=True).execute().data)

    def market_listings(self, guild_id: str, limit: int = 26, offset: int = 0):
        self.expire_due_listings()
        now = datetime.now(timezone.utc).isoformat()
        return (self.db.table('marketplace_listings')
                .select('id,remaining_quantity,price_per_unit,created_at,expires_at,loot_items(slug,display_name,rarity,loot_value),player_profiles!inner(display_name,guild_id)')
                .eq('status', 'active').gt('expires_at', now)
                .eq('player_profiles.guild_id', guild_id)
                .order('created_at', desc=True).range(offset, offset + limit - 1)
                .execute().data)

    def my_market_listings(self, profile_id: str, limit: int = 26, offset: int = 0):
        self.expire_due_listings()
        now = datetime.now(timezone.utc).isoformat()
        return (self.db.table('marketplace_listings')
                .select('id,remaining_quantity,price_per_unit,status,created_at,expires_at,loot_items(slug,display_name,rarity)')
                .eq('seller_id', profile_id).eq('status', 'active').gt('expires_at', now)
                .order('created_at', desc=True).range(offset, offset + limit - 1).execute().data)

    def market_history(self, profile_id: str, limit: int = 25):
        return (self.db.table('marketplace_trades')
                .select('quantity,price_per_unit,gross_total,tax,seller_net,created_at,loot_items(display_name),seller:player_profiles!marketplace_trades_seller_id_fkey(display_name),buyer:player_profiles!marketplace_trades_buyer_id_fkey(display_name)')
                .or_(f'seller_id.eq.{profile_id},buyer_id.eq.{profile_id}')
                .order('created_at', desc=True).limit(limit).execute().data)

    def marketplace_audit(self, guild_id: str):
        """Return compact Marketplace economy totals for the administrator."""
        self.expire_due_listings()
        profiles = (self.db.table('player_profiles')
                    .select('id,salvage_marks')
                    .eq('guild_id', guild_id)
                    .limit(10000)
                    .execute().data or [])
        profile_ids = [row['id'] for row in profiles]
        if not profile_ids:
            return {
                'players': 0, 'salvage_marks': 0, 'active_listings': 0,
                'listed_quantity': 0, 'listed_value': 0, 'trades': 0,
                'gross_sales': 0, 'tax_collected': 0, 'seller_net': 0,
            }

        now = datetime.now(timezone.utc).isoformat()
        listings = (self.db.table('marketplace_listings')
                    .select('remaining_quantity,price_per_unit')
                    .in_('seller_id', profile_ids)
                    .eq('status', 'active')
                    .gt('expires_at', now)
                    .limit(10000)
                    .execute().data or [])
        trades = (self.db.table('marketplace_trades')
                  .select('quantity,gross_total,tax,seller_net')
                  .in_('seller_id', profile_ids)
                  .limit(10000)
                  .execute().data or [])
        return {
            'players': len(profile_ids),
            'salvage_marks': sum(int(row.get('salvage_marks') or 0) for row in profiles),
            'active_listings': len(listings),
            'listed_quantity': sum(int(row.get('remaining_quantity') or 0) for row in listings),
            'listed_value': sum(int(row.get('remaining_quantity') or 0) * int(row.get('price_per_unit') or 0) for row in listings),
            'trades': len(trades),
            'gross_sales': sum(int(row.get('gross_total') or 0) for row in trades),
            'tax_collected': sum(int(row.get('tax') or 0) for row in trades),
            'seller_net': sum(int(row.get('seller_net') or 0) for row in trades),
        }

    def expire_due_listings(self):
        self.db.rpc('expire_due_listings').execute()

    def sell_loot_to_system(self, profile: dict, loot_id: str, quantity: int):
        result = self.db.rpc('sell_loot_to_system', {
            'p_profile_id': profile['id'], 'p_loot_id': loot_id, 'p_quantity': quantity,
        }).execute().data
        if not result:
            raise ValueError('Unable to sell Loot')
        return result[0]

    def create_market_listing(self, profile: dict, loot_id: str, quantity: int, price_per_unit: int):
        result = self.db.rpc('create_market_listing', {
            'p_profile_id': profile['id'], 'p_loot_id': loot_id,
            'p_quantity': quantity, 'p_price_per_unit': price_per_unit,
        }).execute().data
        if not result:
            raise ValueError('Unable to create listing')
        return result[0]

    def buy_market_listing(self, profile: dict, listing_id: str, quantity: int):
        result = self.db.rpc('buy_market_listing', {
            'p_buyer_id': profile['id'], 'p_listing_id': listing_id, 'p_quantity': quantity,
        }).execute().data
        if not result:
            raise ValueError('Unable to buy listing')
        return result[0]

    def cancel_market_listing(self, profile: dict, listing_id: str):
        result = self.db.rpc('cancel_market_listing', {
            'p_profile_id': profile['id'], 'p_listing_id': listing_id,
        }).execute().data
        if not result:
            raise ValueError('Unable to cancel listing')
        return result[0]
