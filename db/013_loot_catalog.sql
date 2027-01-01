-- Wiki loot catalog for future features. This table is intentionally separate from weapon drops.

create table if not exists public.loot_items (
  id uuid primary key default gen_random_uuid(),
  slug text unique not null,
  display_name text not null,
  rarity integer not null default 1 check (rarity between 1 and 5),
  loot_value bigint not null check (loot_value >= 0),
  mass numeric,
  inventory_width integer,
  inventory_height integer,
  icon_url text,
  source_url text not null,
  active boolean not null default true,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists idx_loot_items_rarity on public.loot_items(rarity);
create index if not exists idx_loot_items_value on public.loot_items(loot_value desc);

alter table public.loot_items enable row level security;
revoke all on table public.loot_items from public, anon, authenticated;
grant select, insert, update, delete on table public.loot_items to service_role;
