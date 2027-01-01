-- Atomic part grants, complete level rewards, and accurate collection leaderboard.

create or replace function public.claim_level_reward(p_profile_id uuid)
returns table(level integer, credits_reward integer, already_claimed boolean)
language plpgsql security definer set search_path = public
as $$
declare
  p public.player_profiles%rowtype;
  current_level integer;
  reward_level integer;
  reward integer;
  total_reward integer := 0;
begin
  select * into p from public.player_profiles where id = p_profile_id for update;
  if not found then raise exception 'Player profile not found'; end if;

  current_level := 1 + (p.experience / 100);
  if current_level <= 1 or current_level <= p.last_level_reward then
    return query select current_level, 0, true;
    return;
  end if;

  for reward_level in greatest(p.last_level_reward + 1, 2)..current_level loop
    reward := 250 + (reward_level * 100);
    total_reward := total_reward + reward;
  end loop;

  update public.player_profiles
     set credits = credits + total_reward,
         last_level_reward = current_level,
         updated_at = now()
   where id = p_profile_id;

  return query select current_level, total_reward, false;
end;
$$;

create or replace function public.grant_part_transaction(p_profile_id uuid, p_part_id uuid)
returns table(new_part_quantity integer, new_experience integer, level_rewards jsonb)
language plpgsql security definer set search_path = public
as $$
declare
  p public.player_profiles%rowtype;
  old_quantity integer := 0;
  current_level integer;
  reward_level integer;
  reward integer;
  rewards jsonb := '[]'::jsonb;
  part_slug text;
  part_type text;
begin
  select * into p from public.player_profiles where id = p_profile_id for update;
  if not found then raise exception 'Player profile not found'; end if;

  select coalesce(pp.quantity, 0), wp.part_type, w.slug
    into old_quantity, part_type, part_slug
    from public.weapon_parts wp
    join public.weapons w on w.id = wp.weapon_id
    left join public.player_parts pp on pp.player_id = p_profile_id and pp.part_id = wp.id
   where wp.id = p_part_id;
  if part_slug is null then raise exception 'Weapon part not found'; end if;

  insert into public.player_parts(player_id, part_id, quantity)
    values (p_profile_id, p_part_id, old_quantity + 1)
    on conflict (player_id, part_id) do update
      set quantity = public.player_parts.quantity + 1, updated_at = now()
    returning quantity into new_part_quantity;

  update public.player_profiles
     set total_drops = total_drops + 1,
         experience = experience + 10,
         updated_at = now()
   where id = p_profile_id
   returning experience into new_experience;

  insert into public.game_transactions(guild_id, discord_user_id, transaction_type, item_slug, quantity, metadata)
    values (p.guild_id, p.discord_user_id, 'drop', part_slug, 1,
            jsonb_build_object('part_id', p_part_id, 'part_type', part_type));

  current_level := 1 + (new_experience / 100);
  if current_level > p.last_level_reward and current_level > 1 then
    for reward_level in greatest(p.last_level_reward + 1, 2)..current_level loop
      reward := 250 + (reward_level * 100);
      update public.player_profiles set credits = credits + reward where id = p_profile_id;
      rewards := rewards || jsonb_build_array(jsonb_build_object('level', reward_level, 'credits', reward));
    end loop;
    update public.player_profiles set last_level_reward = current_level, updated_at = now()
      where id = p_profile_id;
  end if;

  level_rewards := rewards;
  return next;
end;
$$;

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
  new_experience integer;
  reward_level integer;
  reward integer;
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
      select id, weapon_id, name into part_row
        from public.weapon_parts
       where rarity = (select max(rarity) from public.weapon_parts where rarity < selected_rarity)
       order by random() limit 1;
    end if;
    if not found then select id, weapon_id, name into part_row from public.weapon_parts order by random() limit 1; end if;
    insert into public.player_parts(player_id, part_id, quantity)
      values (p_profile_id, part_row.id, 1)
      on conflict (player_id, part_id) do update set quantity = public.player_parts.quantity + 1, updated_at = now()
      returning quantity into current_part;
    output := output || jsonb_build_array(jsonb_build_object('part_id', part_row.id, 'quantity', current_part));
  end loop;

  new_experience := p.experience + (p_quantity * 10);
  update public.player_profiles set total_boxes_opened = total_boxes_opened + p_quantity,
    total_drops = total_drops + p_quantity, experience = new_experience, updated_at = now()
    where id = p_profile_id;
  if (1 + new_experience / 100) > p.last_level_reward and (1 + new_experience / 100) > 1 then
    for reward_level in greatest(p.last_level_reward + 1, 2)..(1 + new_experience / 100) loop
      reward := 250 + (reward_level * 100);
      update public.player_profiles set credits = credits + reward where id = p_profile_id;
    end loop;
    update public.player_profiles set last_level_reward = (1 + new_experience / 100), updated_at = now()
      where id = p_profile_id;
  end if;
  insert into public.game_transactions(guild_id, discord_user_id, transaction_type, item_slug, quantity, metadata)
    values (p.guild_id, p.discord_user_id, 'open_key_batch', p_color, p_quantity,
            jsonb_build_object('primary_rarity', p_rarity, 'loot_pool', p_color));
  return query select new_key, output;
end;
$$;

create or replace function public.collection_leaderboard(p_guild_id text, p_limit integer default 10, p_offset integer default 0)
returns table(id uuid, display_name text, discord_user_id text, unique_parts bigint)
language sql stable security definer set search_path = public
as $$
  select p.id, p.display_name, p.discord_user_id, count(pp.part_id)::bigint as unique_parts
    from public.player_profiles p
    left join public.player_parts pp on pp.player_id = p.id and pp.quantity > 0
   where p.guild_id = p_guild_id
   group by p.id, p.display_name, p.discord_user_id
   order by unique_parts desc, p.display_name asc
   limit greatest(1, least(coalesce(p_limit, 10), 100))
  offset greatest(coalesce(p_offset, 0), 0)
$$;

revoke all on function public.claim_level_reward(uuid) from public, anon, authenticated;
revoke all on function public.grant_part_transaction(uuid,uuid) from public, anon, authenticated;
revoke all on function public.open_keys_batch(uuid,text,integer,integer) from public, anon, authenticated;
revoke all on function public.collection_leaderboard(text,integer,integer) from public, anon, authenticated;
grant execute on function public.claim_level_reward(uuid) to service_role;
grant execute on function public.grant_part_transaction(uuid,uuid) to service_role;
grant execute on function public.open_keys_batch(uuid,text,integer,integer) to service_role;
grant execute on function public.collection_leaderboard(text,integer,integer) to service_role;
