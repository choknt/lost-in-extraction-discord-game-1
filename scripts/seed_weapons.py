import json
import os
from urllib.parse import urlsplit, urlunsplit
from pathlib import Path
from supabase import create_client

BASE = Path(__file__).resolve().parents[1]
rows = json.loads((BASE / 'data' / 'weapons.source.json').read_text())
raw_url = os.environ['SUPABASE_URL']
parsed = urlsplit(raw_url)
url = urlunsplit((parsed.scheme, parsed.netloc, '', '', ''))
key = os.environ['SUPABASE_KEY']
cloud = os.getenv('CLOUDINARY_CLOUD_NAME', 'dtpvjdolt')
db = create_client(url, key)

def image_url(slug):
    return f'https://res.cloudinary.com/{cloud}/image/upload/lost-in-extraction-discord-game-1/weapons/{slug}.png'

weapons = []
for r in rows:
    name = 'PKP Pecheneg' if r['slug'] == 'pkp' else r['name']
    weapons.append({
        'slug': r['slug'], 'name': name, 'weapon_type': r['kind_label'] or r['kind'] or 'Unknown',
        'rarity': r['rarity'] or 1, 'caliber': r['caliber'], 'damage': r['damage'] or 0,
        'rpm': r['rpm'] or 0, 'magazine': r['magazine'] or 0, 'loot_value': r['loot_value'] or 0,
        'image_url': image_url(r['slug']), 'source_url': r['source_url'],
    })
db.table('weapons').upsert(weapons, on_conflict='slug').execute()
ids = {r['slug']: r['id'] for r in db.table('weapons').select('id,slug').execute().data}
parts = []
part_types = ('barrel', 'frame', 'bolt', 'magazine', 'stock', 'sight')
prices = {1: 40, 2: 100, 3: 250, 4: 600, 5: 1500}
for r in rows:
    rarity = r['rarity'] or 1
    name = 'PKP Pecheneg' if r['slug'] == 'pkp' else r['name']
    for part_type in part_types:
        parts.append({'weapon_id': ids[r['slug']], 'part_type': part_type,
                      'name': f'{name} - {part_type}', 'rarity': rarity,
                      'sell_price': prices.get(rarity, 40), 'image_url': image_url(r['slug'])})
for i in range(0, len(parts), 100):
    db.table('weapon_parts').upsert(parts[i:i+100], on_conflict='weapon_id,part_type').execute()
db.table('shop_items').upsert([
    {'slug':'key-green','display_name':'กุญแจสีเขียว','item_type':'key','key_color':'green','price':500},
    {'slug':'key-purple','display_name':'กุญแจสีม่วง','item_type':'key','key_color':'purple','price':1500},
    {'slug':'key-orange','display_name':'กุญแจสีส้ม','item_type':'key','key_color':'orange','price':4000},
], on_conflict='slug').execute()
print(f'Seeded {len(weapons)} weapons and {len(parts)} parts.')
