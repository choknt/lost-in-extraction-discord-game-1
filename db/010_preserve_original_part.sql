-- Preserve one original copy when selling duplicate weapon parts.
-- Apply after 005_rewards_settings_transactions.sql.

create or replace function public.sell_part_transaction(p_profile_id uuid, p_part_id uuid, p_quantity integer)
returns table(credits_received integer, part_name text, remaining_quantity integer)
language plpgsql security definer set search_path = public
as $$
declare
  old_quantity integer;
  price integer;
  name_value text;
  new_credits bigint;
  remaining integer;
begin
  if p_quantity is null or p_quantity <= 0 then
    raise exception 'Invalid quantity';
  end if;

  select pp.quantity, wp.sell_price, wp.name
    into old_quantity, price, name_value
    from public.player_parts pp
    join public.weapon_parts wp on wp.id = pp.part_id
   where pp.player_id = p_profile_id
     and pp.part_id = p_part_id
   for update;

  -- Keep one copy for the collection; only duplicates can be sold.
  if old_quantity is null or old_quantity - 1 < p_quantity then
    raise exception 'Not enough duplicate parts';
  end if;

  remaining := old_quantity - p_quantity;
  update public.player_parts
     set quantity = remaining, updated_at = now()
   where player_id = p_profile_id
     and part_id = p_part_id;

  update public.player_profiles
     set credits = credits + (price * p_quantity), updated_at = now()
   where id = p_profile_id
   returning credits into new_credits;

  return query select price * p_quantity, name_value, remaining;
end;
$$;

revoke all on function public.sell_part_transaction(uuid,uuid,integer) from public, anon, authenticated;
grant execute on function public.sell_part_transaction(uuid,uuid,integer) to service_role;
