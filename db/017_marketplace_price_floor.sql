-- Dynamic Marketplace price floor.
-- The floor is the greater of 10% of the Wiki loot value and the rarity floor.

create or replace function public.create_market_listing(p_profile_id uuid, p_loot_id uuid, p_quantity integer, p_price_per_unit bigint)
returns table(listing_id uuid, loot_name text, quantity_listed integer, price_per_unit bigint)
language plpgsql security definer set search_path = public
as $$
declare
  item public.loot_items%rowtype;
  current_quantity integer;
  new_id uuid;
  rarity_floor bigint;
  value_floor bigint;
  minimum_price bigint;
begin
  if p_quantity is null or p_quantity < 1 or p_quantity > 100000 then
    raise exception 'Quantity must be between 1 and 100000';
  end if;
  select * into item from public.loot_items where id = p_loot_id and active = true;
  if not found then raise exception 'Loot item not found'; end if;

  rarity_floor := case item.rarity
    when 1 then 100
    when 2 then 1000
    when 3 then 5000
    when 4 then 25000
    when 5 then 100000
    else 100
  end;
  value_floor := greatest(1, round(item.loot_value * 0.10)::bigint);
  minimum_price := greatest(rarity_floor, value_floor);
  if p_price_per_unit is null or p_price_per_unit < minimum_price or p_price_per_unit > 1000000000 then
    raise exception 'Price must be between % and 1000000000 Salvage Marks per Loot', minimum_price;
  end if;

  select quantity into current_quantity
    from public.player_loot
   where player_id = p_profile_id and loot_id = p_loot_id
   for update;
  if current_quantity is null or current_quantity < p_quantity then raise exception 'Not enough Loot'; end if;
  update public.player_loot set quantity = quantity - p_quantity, updated_at = now()
    where player_id = p_profile_id and loot_id = p_loot_id;
  insert into public.marketplace_listings(seller_id, loot_id, quantity, remaining_quantity, price_per_unit)
    values (p_profile_id, p_loot_id, p_quantity, p_quantity, p_price_per_unit)
    returning id into new_id;
  return query select new_id, item.display_name, p_quantity, p_price_per_unit;
end;
$$;

revoke all on function public.create_market_listing(uuid, uuid, integer, bigint) from public, anon, authenticated;
grant execute on function public.create_market_listing(uuid, uuid, integer, bigint) to service_role;
