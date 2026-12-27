create extension if not exists pgcrypto;

create table if not exists public.weapons (
  id uuid primary key default gen_random_uuid(),
  slug text unique not null,
  name text not null,
  weapon_type text not null,
  rarity integer not null check (rarity between 1 and 5),
  caliber text,
  damage integer,
  rpm integer,
  magazine integer,
  loot_value integer not null default 0,
  image_url text,
  source_url text,
  created_at timestamptz not null default now()
);

create table if not exists public.weapon_parts (
  id uuid primary key default gen_random_uuid(),
  weapon_id uuid not null references public.weapons(id) on delete cascade,
  part_type text not null check (part_type in ('barrel','frame','bolt','magazine','stock','sight')),
  name text not null,
  rarity integer not null check (rarity between 1 and 5),
  sell_price integer not null default 0,
  image_url text,
  unique (weapon_id, part_type)
);

create table if not exists public.player_profiles (
  id uuid primary key default gen_random_uuid(),
  guild_id text not null,
  discord_user_id text not null,
  display_name text not null default 'Unknown',
  avatar_url text,
  credits bigint not null default 500 check (credits >= 0),
  message_count integer not null default 0 check (message_count >= 0),
  total_drops integer not null default 0,
  total_boxes_opened integer not null default 0,
  experience integer not null default 0,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (guild_id, discord_user_id)
);

create table if not exists public.player_parts (
  player_id uuid not null references public.player_profiles(id) on delete cascade,
  part_id uuid not null references public.weapon_parts(id) on delete cascade,
  quantity integer not null default 0 check (quantity >= 0),
  updated_at timestamptz not null default now(),
  primary key (player_id, part_id)
);

create table if not exists public.player_keys (
  player_id uuid primary key references public.player_profiles(id) on delete cascade,
  green integer not null default 0 check (green >= 0),
  purple integer not null default 0 check (purple >= 0),
  orange integer not null default 0 check (orange >= 0),
  updated_at timestamptz not null default now()
);

create table if not exists public.shop_items (
  id uuid primary key default gen_random_uuid(),
  slug text unique not null,
  display_name text not null,
  item_type text not null check (item_type in ('key','part','credit_pack')),
  part_id uuid references public.weapon_parts(id) on delete set null,
  key_color text check (key_color in ('green','purple','orange')),
  price integer not null check (price >= 0),
  stock integer,
  active boolean not null default true
);

create table if not exists public.game_transactions (
  id uuid primary key default gen_random_uuid(),
  guild_id text not null,
  discord_user_id text not null,
  transaction_type text not null,
  item_slug text,
  quantity integer not null default 1,
  credits_delta bigint not null default 0,
  metadata jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now()
);

create table if not exists public.guild_settings (
  guild_id text primary key,
  count_channel_id text,
  drop_channel_id text,
  messages_per_drop integer not null default 20 check (messages_per_drop > 0),
  enabled boolean not null default true,
  updated_at timestamptz not null default now()
);

create index if not exists idx_profiles_guild_credits on public.player_profiles(guild_id, credits desc);
create index if not exists idx_parts_player on public.player_parts(player_id);
create index if not exists idx_transactions_player on public.game_transactions(guild_id, discord_user_id, created_at desc);

alter table public.weapons enable row level security;
alter table public.weapon_parts enable row level security;
alter table public.player_profiles enable row level security;
alter table public.player_parts enable row level security;
alter table public.player_keys enable row level security;
alter table public.shop_items enable row level security;
alter table public.game_transactions enable row level security;
alter table public.guild_settings enable row level security;

create or replace function public.increment_message_count(p_profile_id uuid, p_drop_every integer)
returns table(new_count integer, reached_drop boolean)
language plpgsql
security definer
set search_path = public
as $$
declare c integer;
begin
  if p_drop_every is null or p_drop_every <= 0 then
    raise exception 'p_drop_every must be greater than zero';
  end if;
  update public.player_profiles
  set message_count = message_count + 1, updated_at = now()
  where id = p_profile_id
  returning message_count into c;
  return query select c, (c % p_drop_every = 0);
end;
$$;
