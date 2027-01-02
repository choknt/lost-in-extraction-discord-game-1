-- Extraction runs, player loot inventory, and atomic extraction transactions.

create table if not exists public.extraction_zones (
  slug text primary key,
  display_name text not null,
  description text not null,
  entry_fee bigint not null default 0 check (entry_fee >= 0),
  success_percent integer not null check (success_percent between 1 and 100),
  min_rarity integer not null check (min_rarity between 1 and 5),
  max_rarity integer not null check (max_rarity between 1 and 5),
  active boolean not null default true,
  check (min_rarity <= max_rarity)
);

insert into public.extraction_zones
  (slug, display_name, description, entry_fee, success_percent, min_rarity, max_rarity)
values
  ('safehouse', 'Safehouse', 'A low-risk search with common supplies.', 0, 98, 1, 1),
  ('industrial', 'Industrial Zone', 'Search abandoned workshops for useful equipment.', 2000, 90, 1, 2),
  ('military', 'Military Base', 'A dangerous area with military-grade salvage.', 10000, 78, 2, 3),
  ('underground_lab', 'Underground Lab', 'A high-risk facility with rare technology.', 30000, 62, 3, 4),
  ('black_site', 'Black Site', 'The most dangerous zone and the best loot pool.', 100000, 45, 4, 5)
on conflict (slug) do update set
  display_name = excluded.display_name,
  description = excluded.description,
  entry_fee = excluded.entry_fee,
  success_percent = excluded.success_percent,
  min_rarity = excluded.min_rarity,
  max_rarity = excluded.max_rarity,
  active = true;

create table if not exists public.player_loot (
  player_id uuid not null references public.player_profiles(id) on delete cascade,
  loot_id uuid not null references public.loot_items(id) on delete cascade,
  quantity integer not null default 0 check (quantity >= 0),
  updated_at timestamptz not null default now(),
  primary key (player_id, loot_id)
);

create table if not exists public.extraction_runs (
  id uuid primary key default gen_random_uuid(),
  player_id uuid not null references public.player_profiles(id) on delete cascade,
  weapon_id uuid not null references public.weapons(id) on delete restrict,
  zone_slug text not null references public.extraction_zones(slug),
  entry_fee bigint not null default 0,
  success boolean not null,
  loot_id uuid references public.loot_items(id) on delete set null,
  loot_quantity integer not null default 0,
  created_at timestamptz not null default now()
);

create index if not exists idx_player_loot_player on public.player_loot(player_id, updated_at desc);
create index if not exists idx_extraction_runs_player on public.extraction_runs(player_id, created_at desc);

alter table public.extraction_zones enable row level security;
alter table public.player_loot enable row level security;
alter table public.extraction_runs enable row level security;
revoke all on table public.extraction_zones, public.player_loot, public.extraction_runs from public, anon, authenticated;
grant select on table public.extraction_zones to service_role;
grant select, insert, update on table public.player_loot to service_role;
grant select, insert on table public.extraction_runs to service_role;

drop function if exists public.run_extraction(uuid, uuid, text);
create or replace function public.run_extraction(p_profile_id uuid, p_weapon_id uuid, p_zone_slug text)
returns table(
  success boolean,
  zone_slug text,
  zone_name text,
  entry_fee bigint,
  credits_remaining bigint,
  weapon_name text,
  loot_id uuid,
  loot_name text,
  loot_rarity integer,
  loot_icon_url text,
  loot_quantity integer
)
language plpgsql security definer set search_path = public
as $$
declare
  p public.player_profiles%rowtype;
  zone_row public.extraction_zones%rowtype;
  weapon_row public.weapons%rowtype;
  loot_row record;
  did_extract boolean;
  new_loot_quantity integer := 0;
  roll integer;
begin
  select * into zone_row
    from public.extraction_zones
   where slug = p_zone_slug and active = true;
  if not found then raise exception 'Extraction zone not found'; end if;

  select * into p from public.player_profiles where id = p_profile_id for update;
  if not found then raise exception 'Player profile not found'; end if;
  if p.credits < zone_row.entry_fee then
    raise exception 'You need % Credits to enter this zone', zone_row.entry_fee;
  end if;

  select w.* into weapon_row
    from public.assembled_weapons aw
    join public.weapons w on w.id = aw.weapon_id
   where aw.player_id = p_profile_id and aw.weapon_id = p_weapon_id;
  if not found then raise exception 'You must select one of your assembled weapons'; end if;

  update public.player_profiles
     set credits = credits - zone_row.entry_fee, updated_at = now()
   where id = p_profile_id
   returning credits into credits_remaining;

  roll := floor(random() * 100)::integer + 1;
  did_extract := roll <= zone_row.success_percent;

  if did_extract then
    select li.id, li.display_name, li.rarity, li.icon_url
      into loot_row
      from public.loot_items li
     where li.active = true
       and li.rarity between zone_row.min_rarity and zone_row.max_rarity
     order by random()
     limit 1;
    if not found then raise exception 'No loot is configured for this zone'; end if;

    insert into public.player_loot(player_id, loot_id, quantity)
      values (p_profile_id, loot_row.id, 1)
      on conflict on constraint player_loot_pkey do update
        set quantity = public.player_loot.quantity + 1, updated_at = now()
      returning quantity into new_loot_quantity;

    insert into public.extraction_runs(player_id, weapon_id, zone_slug, entry_fee, success, loot_id, loot_quantity)
      values (p_profile_id, p_weapon_id, p_zone_slug, zone_row.entry_fee, true, loot_row.id, 1);

    insert into public.game_transactions(guild_id, discord_user_id, transaction_type, item_slug, quantity, credits_delta, metadata)
      values (p.guild_id, p.discord_user_id, 'extraction_loot', loot_row.id::text, 1, -zone_row.entry_fee,
              jsonb_build_object('zone', p_zone_slug, 'weapon_id', p_weapon_id, 'loot_id', loot_row.id));
  else
    insert into public.extraction_runs(player_id, weapon_id, zone_slug, entry_fee, success)
      values (p_profile_id, p_weapon_id, p_zone_slug, zone_row.entry_fee, false);

    insert into public.game_transactions(guild_id, discord_user_id, transaction_type, item_slug, quantity, credits_delta, metadata)
      values (p.guild_id, p.discord_user_id, 'extraction_failed', p_zone_slug, 1, -zone_row.entry_fee,
              jsonb_build_object('zone', p_zone_slug, 'weapon_id', p_weapon_id));
  end if;

  return query select
    did_extract,
    zone_row.slug,
    zone_row.display_name,
    zone_row.entry_fee,
    credits_remaining,
    weapon_row.name,
    case when did_extract then loot_row.id else null end,
    case when did_extract then loot_row.display_name else null end,
    case when did_extract then loot_row.rarity else null end,
    case when did_extract then loot_row.icon_url else null end,
    case when did_extract then new_loot_quantity else 0 end;
end;
$$;

revoke all on function public.run_extraction(uuid, uuid, text) from public, anon, authenticated;
grant execute on function public.run_extraction(uuid, uuid, text) to service_role;
