-- Align System Sale rewards with the Marketplace dynamic price floor.
-- System Sale pays the same minimum value per Loot item, including rarity floors.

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

  select * into p
    from public.player_profiles
   where id = p_profile_id
   for update;

  select * into item
    from public.loot_items
   where id = p_loot_id and active = true;
  if not found then
    raise exception 'Loot item not found';
  end if;

  select quantity into current_quantity
    from public.player_loot
   where player_id = p_profile_id and loot_id = p_loot_id
   for update;
  if current_quantity is null or current_quantity < p_quantity then
    raise exception 'Not enough Loot. Available: %', coalesce(current_quantity, 0);
  end if;

  rarity_floor := case item.rarity
    when 1 then 100
    when 2 then 1000
    when 3 then 5000
    when 4 then 25000
    when 5 then 100000
    else 100
  end;
  value_floor := greatest(1, round(item.loot_value * 0.10)::bigint);
  payout_per_unit := greatest(rarity_floor, value_floor);
  payout := payout_per_unit * p_quantity;

  update public.player_loot
     set quantity = quantity - p_quantity, updated_at = now()
   where player_id = p_profile_id and loot_id = p_loot_id;

  update public.player_profiles
     set salvage_marks = salvage_marks + payout, updated_at = now()
   where id = p_profile_id
   returning salvage_marks into new_balance;

  insert into public.salvage_marks_ledger(player_id, amount, balance_after, transaction_type, metadata)
    values (
      p_profile_id,
      payout,
      new_balance,
      'system_sale',
      jsonb_build_object(
        'loot_id', p_loot_id,
        'quantity', p_quantity,
        'price_per_unit', payout_per_unit
      )
    );

  return query select item.display_name, p_quantity, payout, new_balance;
end;
$$;

revoke all on function public.sell_loot_to_system(uuid, uuid, integer) from public, anon, authenticated;
grant execute on function public.sell_loot_to_system(uuid, uuid, integer) to service_role;
