-- Salvage Marks and player Loot marketplace.
-- Salvage Marks are separate from Credits and are used only by Marketplace features.

alter table public.player_profiles
  add column if not exists salvage_marks bigint not null default 0 check (salvage_marks >= 0);

create index if not exists idx_profiles_guild_salvage_marks
  on public.player_profiles(guild_id, salvage_marks desc);

create table if not exists public.salvage_marks_ledger (
  id uuid primary key default gen_random_uuid(),
  player_id uuid not null references public.player_profiles(id) on delete cascade,
  amount bigint not null check (amount <> 0),
  balance_after bigint not null check (balance_after >= 0),
  transaction_type text not null,
  metadata jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now()
);

create index if not exists idx_salvage_ledger_player
  on public.salvage_marks_ledger(player_id, created_at desc);

create table if not exists public.marketplace_listings (
  id uuid primary key default gen_random_uuid(),
  seller_id uuid not null references public.player_profiles(id) on delete cascade,
  loot_id uuid not null references public.loot_items(id) on delete restrict,
  quantity integer not null check (quantity > 0),
  remaining_quantity integer not null check (remaining_quantity >= 0 and remaining_quantity <= quantity),
  price_per_unit bigint not null check (price_per_unit > 0),
  status text not null default 'active' check (status in ('active', 'sold', 'cancelled')),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists idx_marketplace_active
  on public.marketplace_listings(status, created_at desc);
create index if not exists idx_marketplace_seller
  on public.marketplace_listings(seller_id, status, created_at desc);

create table if not exists public.marketplace_trades (
  id uuid primary key default gen_random_uuid(),
  listing_id uuid not null references public.marketplace_listings(id) on delete restrict,
  seller_id uuid not null references public.player_profiles(id) on delete restrict,
  buyer_id uuid not null references public.player_profiles(id) on delete restrict,
  loot_id uuid not null references public.loot_items(id) on delete restrict,
  quantity integer not null check (quantity > 0),
  price_per_unit bigint not null check (price_per_unit > 0),
  gross_total bigint not null check (gross_total > 0),
  tax bigint not null check (tax >= 0),
  seller_net bigint not null check (seller_net > 0),
  created_at timestamptz not null default now()
);

create index if not exists idx_marketplace_trades_buyer
  on public.marketplace_trades(buyer_id, created_at desc);
create index if not exists idx_marketplace_trades_seller
  on public.marketplace_trades(seller_id, created_at desc);

alter table public.salvage_marks_ledger enable row level security;
alter table public.marketplace_listings enable row level security;
alter table public.marketplace_trades enable row level security;
revoke all on table public.salvage_marks_ledger, public.marketplace_listings, public.marketplace_trades from public, anon, authenticated;
grant select, insert on table public.salvage_marks_ledger to service_role;
grant select, insert, update on table public.marketplace_listings to service_role;
grant select, insert on table public.marketplace_trades to service_role;

drop function if exists public.run_extraction(uuid, uuid, text);
create or replace function public.run_extraction(p_profile_id uuid, p_weapon_id uuid, p_zone_slug text)
returns table(
  success boolean, zone_slug text, zone_name text, entry_fee bigint,
  credits_remaining bigint, weapon_name text, loot_id uuid, loot_name text,
  loot_rarity integer, loot_icon_url text, loot_quantity integer,
  daily_runs integer, daily_limit integer, salvage_marks_awarded bigint,
  salvage_marks_remaining bigint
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
  daily_limit_value integer := 10;
  daily_runs_value integer;
  salvage_award bigint := 0;
  roll integer;
begin
  select * into zone_row from public.extraction_zones
   where slug = p_zone_slug and active = true;
  if not found then raise exception 'Extraction zone not found'; end if;
  select * into p from public.player_profiles where id = p_profile_id for update;
  if not found then raise exception 'Player profile not found'; end if;
  select count(*)::integer into daily_runs_value from public.extraction_runs
   where player_id = p_profile_id and created_at >= date_trunc('day', now());
  if daily_runs_value >= daily_limit_value then
    raise exception 'Daily extraction limit reached (%/%). Try again tomorrow', daily_runs_value, daily_limit_value;
  end if;
  if p.credits < zone_row.entry_fee then
    raise exception 'You need % Credits to enter this zone', zone_row.entry_fee;
  end if;
  select w.* into weapon_row from public.assembled_weapons aw
    join public.weapons w on w.id = aw.weapon_id
   where aw.player_id = p_profile_id and aw.weapon_id = p_weapon_id;
  if not found then raise exception 'You must select one of your assembled weapons'; end if;

  update public.player_profiles set credits = credits - zone_row.entry_fee, updated_at = now()
   where id = p_profile_id returning credits into credits_remaining;
  roll := floor(random() * 100)::integer + 1;
  did_extract := roll <= zone_row.success_percent;

  if did_extract then
    select li.id, li.display_name, li.rarity, li.icon_url into loot_row
      from public.loot_items li
     where li.active = true and li.rarity between zone_row.min_rarity and zone_row.max_rarity
     order by random() limit 1;
    if not found then raise exception 'No loot is configured for this zone'; end if;
    salvage_award := case loot_row.rarity when 1 then 2 when 2 then 5 when 3 then 15 when 4 then 40 when 5 then 100 else 1 end;
    insert into public.player_loot(player_id, loot_id, quantity) values (p_profile_id, loot_row.id, 1)
      on conflict on constraint player_loot_pkey do update
      set quantity = public.player_loot.quantity + 1, updated_at = now()
      returning quantity into new_loot_quantity;
    insert into public.salvage_marks_ledger(player_id, amount, balance_after, transaction_type, metadata)
      values (p_profile_id, salvage_award, p.salvage_marks + salvage_award, 'extraction_reward',
              jsonb_build_object('loot_id', loot_row.id, 'rarity', loot_row.rarity, 'zone', p_zone_slug));
    update public.player_profiles set salvage_marks = salvage_marks + salvage_award, updated_at = now()
      where id = p_profile_id returning salvage_marks into salvage_marks_remaining;
    insert into public.extraction_runs(player_id, weapon_id, zone_slug, entry_fee, success, loot_id, loot_quantity)
      values (p_profile_id, p_weapon_id, p_zone_slug, zone_row.entry_fee, true, loot_row.id, 1);
    insert into public.game_transactions(guild_id, discord_user_id, transaction_type, item_slug, quantity, credits_delta, metadata)
      values (p.guild_id, p.discord_user_id, 'extraction_loot', loot_row.id::text, 1, -zone_row.entry_fee,
              jsonb_build_object('zone', p_zone_slug, 'weapon_id', p_weapon_id, 'loot_id', loot_row.id, 'salvage_marks', salvage_award));
  else
    insert into public.extraction_runs(player_id, weapon_id, zone_slug, entry_fee, success)
      values (p_profile_id, p_weapon_id, p_zone_slug, zone_row.entry_fee, false);
    salvage_marks_remaining := p.salvage_marks;
    insert into public.game_transactions(guild_id, discord_user_id, transaction_type, item_slug, quantity, credits_delta, metadata)
      values (p.guild_id, p.discord_user_id, 'extraction_failed', p_zone_slug, 1, -zone_row.entry_fee,
              jsonb_build_object('zone', p_zone_slug, 'weapon_id', p_weapon_id));
  end if;

  daily_runs_value := daily_runs_value + 1;
  return query select did_extract, zone_row.slug, zone_row.display_name, zone_row.entry_fee,
    credits_remaining, weapon_row.name, case when did_extract then loot_row.id else null end,
    case when did_extract then loot_row.display_name else null end,
    case when did_extract then loot_row.rarity else null end,
    case when did_extract then loot_row.icon_url else null end,
    case when did_extract then new_loot_quantity else 0 end,
    daily_runs_value, daily_limit_value, salvage_award, salvage_marks_remaining;
end;
$$;

create or replace function public.sell_loot_to_system(p_profile_id uuid, p_loot_id uuid, p_quantity integer)
returns table(loot_name text, quantity_sold integer, salvage_marks_received bigint, salvage_marks_remaining bigint)
language plpgsql security definer set search_path = public
as $$
declare
  p public.player_profiles%rowtype;
  item public.loot_items%rowtype;
  current_quantity integer;
  payout bigint;
  new_balance bigint;
begin
  if p_quantity is null or p_quantity < 1 or p_quantity > 100000 then raise exception 'Quantity must be between 1 and 100000'; end if;
  select * into p from public.player_profiles where id = p_profile_id for update;
  select * into item from public.loot_items where id = p_loot_id and active = true;
  if not found then raise exception 'Loot item not found'; end if;
  select quantity into current_quantity from public.player_loot where player_id = p_profile_id and loot_id = p_loot_id for update;
  if current_quantity is null or current_quantity < p_quantity then raise exception 'Not enough Loot'; end if;
  payout := greatest(1, round(item.loot_value / 1000.0)::bigint) * p_quantity;
  update public.player_loot set quantity = quantity - p_quantity, updated_at = now()
    where player_id = p_profile_id and loot_id = p_loot_id;
  update public.player_profiles set salvage_marks = salvage_marks + payout, updated_at = now()
    where id = p_profile_id returning salvage_marks into new_balance;
  insert into public.salvage_marks_ledger(player_id, amount, balance_after, transaction_type, metadata)
    values (p_profile_id, payout, new_balance, 'system_sale', jsonb_build_object('loot_id', p_loot_id, 'quantity', p_quantity));
  return query select item.display_name, p_quantity, payout, new_balance;
end;
$$;

create or replace function public.create_market_listing(p_profile_id uuid, p_loot_id uuid, p_quantity integer, p_price_per_unit bigint)
returns table(listing_id uuid, loot_name text, quantity_listed integer, price_per_unit bigint)
language plpgsql security definer set search_path = public
as $$
declare
  item public.loot_items%rowtype;
  current_quantity integer;
  new_id uuid;
begin
  if p_quantity is null or p_quantity < 1 or p_quantity > 100000 then raise exception 'Quantity must be between 1 and 100000'; end if;
  if p_price_per_unit is null or p_price_per_unit < 1 or p_price_per_unit > 1000000000 then raise exception 'Price must be between 1 and 1000000000 Salvage Marks'; end if;
  select * into item from public.loot_items where id = p_loot_id and active = true;
  if not found then raise exception 'Loot item not found'; end if;
  select quantity into current_quantity from public.player_loot where player_id = p_profile_id and loot_id = p_loot_id for update;
  if current_quantity is null or current_quantity < p_quantity then raise exception 'Not enough Loot'; end if;
  update public.player_loot set quantity = quantity - p_quantity, updated_at = now()
    where player_id = p_profile_id and loot_id = p_loot_id;
  insert into public.marketplace_listings(seller_id, loot_id, quantity, remaining_quantity, price_per_unit)
    values (p_profile_id, p_loot_id, p_quantity, p_quantity, p_price_per_unit) returning id into new_id;
  return query select new_id, item.display_name, p_quantity, p_price_per_unit;
end;
$$;

create or replace function public.buy_market_listing(p_buyer_id uuid, p_listing_id uuid, p_quantity integer)
returns table(loot_name text, quantity_bought integer, gross_total bigint, tax bigint, seller_net bigint, buyer_balance bigint)
language plpgsql security definer set search_path = public
as $$
declare
  listing public.marketplace_listings%rowtype;
  item public.loot_items%rowtype;
  buyer public.player_profiles%rowtype;
  seller public.player_profiles%rowtype;
  gross bigint;
  tax_value bigint;
  net bigint;
  new_balance bigint;
begin
  if p_quantity is null or p_quantity < 1 then raise exception 'Quantity must be at least 1'; end if;
  select * into listing from public.marketplace_listings where id = p_listing_id for update;
  if not found or listing.status <> 'active' or listing.remaining_quantity < p_quantity then raise exception 'Listing is unavailable or has insufficient quantity'; end if;
  if listing.seller_id = p_buyer_id then raise exception 'You cannot buy your own listing'; end if;
  select * into buyer from public.player_profiles where id = p_buyer_id for update;
  select * into seller from public.player_profiles where id = listing.seller_id for update;
  if buyer.guild_id <> seller.guild_id then raise exception 'This listing belongs to another server'; end if;
  gross := listing.price_per_unit * p_quantity;
  tax_value := floor(gross * 0.07)::bigint;
  net := gross - tax_value;
  if buyer.salvage_marks < gross then raise exception 'Not enough Salvage Marks'; end if;
  update public.player_profiles set salvage_marks = salvage_marks - gross, updated_at = now()
    where id = buyer.id returning salvage_marks into new_balance;
  update public.player_profiles set salvage_marks = salvage_marks + net, updated_at = now() where id = seller.id;
  insert into public.player_loot(player_id, loot_id, quantity) values (buyer.id, listing.loot_id, p_quantity)
    on conflict on constraint player_loot_pkey do update set quantity = public.player_loot.quantity + p_quantity, updated_at = now();
  update public.marketplace_listings set remaining_quantity = remaining_quantity - p_quantity,
    status = case when remaining_quantity - p_quantity = 0 then 'sold' else 'active' end, updated_at = now()
    where id = listing.id;
  insert into public.marketplace_trades(listing_id, seller_id, buyer_id, loot_id, quantity, price_per_unit, gross_total, tax, seller_net)
    values (listing.id, seller.id, buyer.id, listing.loot_id, p_quantity, listing.price_per_unit, gross, tax_value, net);
  insert into public.salvage_marks_ledger(player_id, amount, balance_after, transaction_type, metadata)
    values (buyer.id, -gross, new_balance, 'market_purchase', jsonb_build_object('listing_id', listing.id, 'quantity', p_quantity));
  insert into public.salvage_marks_ledger(player_id, amount, balance_after, transaction_type, metadata)
    values (seller.id, net, seller.salvage_marks + net, 'market_sale', jsonb_build_object('listing_id', listing.id, 'quantity', p_quantity, 'tax', tax_value));
  select * into item from public.loot_items where id = listing.loot_id;
  return query select item.display_name, p_quantity, gross, tax_value, net, new_balance;
end;
$$;

create or replace function public.cancel_market_listing(p_profile_id uuid, p_listing_id uuid)
returns table(loot_name text, quantity_returned integer)
language plpgsql security definer set search_path = public
as $$
declare
  listing public.marketplace_listings%rowtype;
  item public.loot_items%rowtype;
begin
  select * into listing from public.marketplace_listings where id = p_listing_id and seller_id = p_profile_id for update;
  if not found or listing.status <> 'active' then raise exception 'Listing is not active'; end if;
  update public.marketplace_listings set status = 'cancelled', updated_at = now() where id = listing.id;
  insert into public.player_loot(player_id, loot_id, quantity) values (p_profile_id, listing.loot_id, listing.remaining_quantity)
    on conflict on constraint player_loot_pkey do update set quantity = public.player_loot.quantity + listing.remaining_quantity, updated_at = now();
  select * into item from public.loot_items where id = listing.loot_id;
  return query select item.display_name, listing.remaining_quantity;
end;
$$;

revoke all on function public.run_extraction(uuid, uuid, text) from public, anon, authenticated;
revoke all on function public.sell_loot_to_system(uuid, uuid, integer) from public, anon, authenticated;
revoke all on function public.create_market_listing(uuid, uuid, integer, bigint) from public, anon, authenticated;
revoke all on function public.buy_market_listing(uuid, uuid, integer) from public, anon, authenticated;
revoke all on function public.cancel_market_listing(uuid, uuid) from public, anon, authenticated;
grant execute on function public.run_extraction(uuid, uuid, text) to service_role;
grant execute on function public.sell_loot_to_system(uuid, uuid, integer) to service_role;
grant execute on function public.create_market_listing(uuid, uuid, integer, bigint) to service_role;
grant execute on function public.buy_market_listing(uuid, uuid, integer) to service_role;
grant execute on function public.cancel_market_listing(uuid, uuid) to service_role;
