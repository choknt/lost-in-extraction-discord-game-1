import json
import os
from urllib.parse import urlsplit, urlunsplit
from pathlib import Path
from supabase import create_client

BASE = Path(__file__).resolve().parents[1]
rows = json.loads((BASE / "data" / "loot.source.json").read_text())
raw_url = os.environ["SUPABASE_URL"]
parsed = urlsplit(raw_url)
url = urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))
db = create_client(url, os.environ["SUPABASE_KEY"])

for start in range(0, len(rows), 100):
    db.table("loot_items").upsert(rows[start:start + 100], on_conflict="slug").execute()

print(f"Seeded {len(rows)} Wiki loot items.")
