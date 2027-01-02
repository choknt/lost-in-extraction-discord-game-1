-- Marketplace economy and listing lifecycle improvements.
-- System Sale pays 30% of the dynamic Marketplace floor.
-- Player listings are limited to 10 active listings and expire after 24 hours.

alter table public.marketplace_listings
  add column if not exists expires_at timestamptz;

update public.marketplace_listings
   set expires_at = coalesce(expires_at, created_at + interval '24 hours')
 where expires_at is null;

alter table public.marketplace_listings
  alter column expires_at set default (now() + interval '24 hours'),
  alter column expires_at set not null;

drop index if exists idx_marketplace_active;
create index if not exists idx_marketplace_active
  on public.marketplace_listings(status, expires_at, created_at desc);

alter table public.marketplace_listings drop constraint if exists marketplace_listings_status_check;
alter table public.marketplace_listings
  add constraint marketplace_listings_status_check
  check (status in ('active', 'sold', 'cancelled', 'expired'));

create or replace function public.sell_loot_to_system(p_profile_id uuid, p_loot_id uuid, p_quantity integer)
returns table(loot_name text, quantity_sold integer, salvage_marks_received bigint, salvage_marks_remaining bigint)
language plpgsql security definer set search_path = public
as $$
declare
  p public.player_profiles%rowtype;
  item public.loot_items%rowtype;
  current_quantity integer;
  payout_per_unit bigint;
  payout bigint;
  new_balance bigint;
  rarity_floor bigint;
  value_floor bigint;
begin
  if p_quantity is null or p_quantity < 1 or p_quantity > 100000 then
    raise exception 'Quantity must be between 1 and 100000';
  end if;
  select * into p from public.player_profiles where id = p_profile_id for update;
  select * into item from public.loot_items where id = p_loot_id and active = true;
  if not found then raise exception 'Loot item not found'; end if;
  select quantity into current_quantity from public.player_loot
   where player_id = p_profile_id and loot_id = p_loot_id for update;
  if current_quantity is null or current_quantity < p_quantity then
    raise exception 'Not enough Loot. Available: %', coalesce(current_quantity, 0);
  end if;
  rarity_floor := case item.rarity when 1 then 100 when 2 then 1000 when 3 then 5000 when 4 then 25000 when 5 then 100000 else 100 end;
  value_floor := greatest(1, round(item.loot_value * 0.10)::bigint);
  payout_per_unit := greatest(rarity_floor, value_floor) * 30 / 100;
  payout_per_unit := greatest(1, payout_per_unit);
  payout := payout_per_unit * p_quantity;
  update public.player_loot set quantity = quantity - p_quantity, updated_at = now()
   where player_id = p_profile_id and loot_id = p_loot_id;
  update public.player_profiles set salvage_marks = salvage_marks + payout, updated_at = now()
   where id = p_profile_id returning salvage_marks into new_balance;
  insert into public.salvage_marks_ledger(player_id, amount, balance_after, transaction_type, metadata)
    values (p_profile_id, payout, new_balance, 'system_sale', jsonb_build_object('loot_id', p_loot_id, 'quantity', p_quantity, 'price_per_unit', payout_per_unit, 'floor_percentage', 30));
  return query select item.display_name, p_quantity, payout, new_balance;
end;
$$;

create or replace function public.create_market_listing(p_profile_id uuid, p_loot_id uuid, p_quantity integer, p_price_per_unit bigint)
returns table(listing_id uuid, loot_name text, quantity_listed integer, price_per_unit bigint)
language plpgsql security definer set search_path = public
as $$
declare
  seller public.player_profiles%rowtype;
  item public.loot_items%rowtype;
  current_quantity integer;
  active_count integer;
  new_id uuid;
  rarity_floor bigint;
  value_floor bigint;
  minimum_price bigint;
begin
  if p_quantity is null or p_quantity < 1 or p_quantity > 100000 then raise exception 'Quantity must be between 1 and 100000'; end if;
  if p_price_per_unit is null or p_price_per_unit > 1000000000 then raise exception 'Price must be between 1 and 1000000000 Salvage Marks'; end if;
  select * into seller from public.player_profiles where id = p_profile_id for update;
  if not found then raise exception 'Player profile not found'; end if;
  update public.marketplace_listings set status = 'expired', updated_at = now()
   where seller_id = p_profile_id and status = 'active' and expires_at <= now();
  select count(*)::integer into active_count from public.marketplace_listings
   where seller_id = p_profile_id and status = 'active' and expires_at > now();
  if active_count >= 10 then raise exception 'You can have at most 10 active listings'; end if;
  select * into item from public.loot_items where id = p_loot_id and active = true;
  if not found then raise exception 'Loot item not found'; end if;
  rarity_floor := case item.rarity when 1 then 100 when 2 then 1000 when 3 then 5000 when 4 then 25000 when 5 then 100000 else 100 end;
  value_floor := greatest(1, round(item.loot_value * 0.10)::bigint);
  minimum_price := greatest(rarity_floor, value_floor);
  if p_price_per_unit < minimum_price then raise exception 'Minimum price: % Salvage Marks per Loot', minimum_price; end if;
  select quantity into current_quantity from public.player_loot where player_id = p_profile_id and loot_id = p_loot_id for update;
  if current_quantity is null or current_quantity < p_quantity then raise exception 'Not enough Loot. Available: %', coalesce(current_quantity, 0); end if;
  update public.player_loot set quantity = quantity - p_quantity, updated_at = now() where player_id = p_profile_id and loot_id = p_loot_id;
  insert into public.marketplace_listings(seller_id, loot_id, quantity, remaining_quantity, price_per_unit, expires_at)
    values (p_profile_id, p_loot_id, p_quantity, p_quantity, p_price_per_unit, now() + interval '24 hours') returning id into new_id;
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
  if not found then raise exception 'Listing not found'; end if;
  if listing.status = 'active' and listing.expires_at <= now() then
    update public.marketplace_listings set status = 'expired', updated_at = now() where id = listing.id;
    raise exception 'This listing has expired';
  end if;
  if listing.status <> 'active' or listing.remaining_quantity < p_quantity then raise exception 'Listing is unavailable or has insufficient quantity'; end if;
  if listing.seller_id = p_buyer_id then raise exception 'You cannot buy your own listing'; end if;
  select * into buyer from public.player_profiles where id = p_buyer_id for update;
  select * into seller from public.player_profiles where id = listing.seller_id for update;
  if buyer.guild_id <> seller.guild_id then raise exception 'This listing belongs to another server'; end if;
  gross := listing.price_per_unit * p_quantity;
  tax_value := floor(gross * 0.07)::bigint;
  net := gross - tax_value;
  if buyer.salvage_marks < gross then raise exception 'Not enough Salvage Marks'; end if;
  update public.player_profiles set salvage_marks = salvage_marks - gross, updated_at = now() where id = buyer.id returning salvage_marks into new_balance;
  update public.player_profiles set salvage_marks = salvage_marks + net, updated_at = now() where id = seller.id;
  insert into public.player_loot(player_id, loot_id, quantity) values (buyer.id, listing.loot_id, p_quantity)
    on conflict on constraint player_loot_pkey do update set quantity = public.player_loot.quantity + p_quantity, updated_at = now();
  update public.marketplace_listings set remaining_quantity = remaining_quantity - p_quantity, status = case when remaining_quantity - p_quantity = 0 then 'sold' else 'active' end, updated_at = now() where id = listing.id;
  insert into public.marketplace_trades(listing_id, seller_id, buyer_id, loot_id, quantity, price_per_unit, gross_total, tax, seller_net)
    values (listing.id, seller.id, buyer.id, listing.loot_id, p_quantity, listing.price_per_unit, gross, tax_value, net);
  insert into public.salvage_marks_ledger(player_id, amount, balance_after, transaction_type, metadata) values (buyer.id, -gross, new_balance, 'market_purchase', jsonb_build_object('listing_id', listing.id, 'quantity', p_quantity));
  insert into public.salvage_marks_ledger(player_id, amount, balance_after, transaction_type, metadata) values (seller.id, net, seller.salvage_marks + net, 'market_sale', jsonb_build_object('listing_id', listing.id, 'quantity', p_quantity, 'tax', tax_value));
  select * into item from public.loot_items where id = listing.loot_id;
  return query select item.display_name, p_quantity, gross, tax_value, net, new_balance;
end;
$$;

revoke all on function public.sell_loot_to_system(uuid, uuid, integer) from public, anon, authenticated;
revoke all on function public.create_market_listing(uuid, uuid, integer, bigint) from public, anon, authenticated;
revoke all on function public.buy_market_listing(uuid, uuid, integer) from public, anon, authenticated;
grant execute on function public.sell_loot_to_system(uuid, uuid, integer) to service_role;
grant execute on function public.create_market_listing(uuid, uuid, integer, bigint) to service_role;
grant execute on function public.buy_market_listing(uuid, uuid, integer) to service_role;
