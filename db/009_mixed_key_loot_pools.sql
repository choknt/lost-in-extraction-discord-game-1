-- Mixed loot pools for colored keys.
-- Green, Purple, and Orange keys now select from weighted rarity pools instead
-- of locking each key to one rarity. This keeps Orange Keys from returning
-- only the single Legendary RPG-7 set.

create or replace function public.open_keys_batch(
  p_profile_id uuid,
  p_color text,
  p_quantity integer,
  p_rarity integer
)
returns table(new_key_quantity integer, rewards jsonb)
language plpgsql security definer set search_path = public
as $$
declare
  key_count integer;
  new_key integer;
  part_row record;
  current_part integer;
  output jsonb := '[]'::jsonb;
  p public.player_profiles%rowtype;
  i integer;
  roll double precision;
  selected_rarity integer;
begin
  if p_color not in ('green','purple','orange') then raise exception 'Invalid key color'; end if;
  if p_quantity is null or p_quantity < 1 or p_quantity > 1000 then raise exception 'Quantity must be between 1 and 1000'; end if;
  if p_rarity not between 1 and 5 then raise exception 'Invalid rarity'; end if;
  select case p_color when 'green' then green when 'purple' then purple when 'orange' then orange end
    into key_count from public.player_keys where player_id = p_profile_id for update;
  if key_count is null or key_count < p_quantity then raise exception 'Not enough keys'; end if;
  select * into p from public.player_profiles where id = p_profile_id for update;
  new_key := key_count - p_quantity;
  update public.player_keys set
    green = case when p_color = 'green' then new_key else green end,
    purple = case when p_color = 'purple' then new_key else purple end,
    orange = case when p_color = 'orange' then new_key else orange end,
    updated_at = now()
    where player_id = p_profile_id;

  for i in 1..p_quantity loop
    roll := random();
    selected_rarity := case p_color
      when 'green' then case when roll < 0.75 then 1 when roll < 0.95 then 2 else 3 end
      when 'purple' then case when roll < 0.10 then 1 when roll < 0.50 then 2 when roll < 0.90 then 3 else 4 end
      when 'orange' then case when roll < 0.05 then 1 when roll < 0.20 then 2 when roll < 0.55 then 3 when roll < 0.90 then 4 else 5 end
    end;

    select id, weapon_id, name into part_row
      from public.weapon_parts where rarity = selected_rarity order by random() limit 1;
    if not found then
      -- The current catalog has no Epic (rarity 4) weapons yet. If a selected
      -- tier is empty, use the closest lower available tier instead of falling
      -- back to every part and making the pool unpredictable.
      select id, weapon_id, name into part_row
        from public.weapon_parts
        where rarity = (select max(rarity) from public.weapon_parts where rarity < selected_rarity)
        order by random() limit 1;
    end if;
    if not found then
      select id, weapon_id, name into part_row
        from public.weapon_parts order by random() limit 1;
    end if;

    insert into public.player_parts(player_id, part_id, quantity)
      values (p_profile_id, part_row.id, 1)
      on conflict (player_id, part_id) do update set quantity = public.player_parts.quantity + 1, updated_at = now()
      returning quantity into current_part;
    output := output || jsonb_build_array(jsonb_build_object('part_id', part_row.id, 'quantity', current_part));
  end loop;

  update public.player_profiles set total_boxes_opened = total_boxes_opened + p_quantity,
    total_drops = total_drops + p_quantity, experience = experience + (p_quantity * 10), updated_at = now()
    where id = p_profile_id;
  insert into public.game_transactions(guild_id, discord_user_id, transaction_type, item_slug, quantity, metadata)
    values (p.guild_id, p.discord_user_id, 'open_key_batch', p_color, p_quantity,
            jsonb_build_object('primary_rarity', p_rarity, 'loot_pool', p_color));
  return query select new_key, output;
end;
$$;

revoke all on function public.open_keys_batch(uuid,text,integer,integer) from public, anon, authenticated;
grant execute on function public.open_keys_batch(uuid,text,integer,integer) to service_role;
