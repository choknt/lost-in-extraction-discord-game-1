-- Rewards, guild controls, and transactional game actions.
-- Apply with the Supabase service-role migration workflow.

alter table public.player_profiles
  add column if not exists daily_claimed_at timestamptz,
  add column if not exists daily_streak integer not null default 0 check (daily_streak >= 0),
  add column if not exists last_level_reward integer not null default 0 check (last_level_reward >= 0);

create index if not exists idx_profiles_guild_experience
  on public.player_profiles(guild_id, experience desc);
create index if not exists idx_transactions_type_created
  on public.game_transactions(transaction_type, created_at desc);

create or replace function public.claim_daily_reward(p_profile_id uuid)
returns table(daily_streak integer, credits_reward integer, key_color text, key_amount integer, xp_reward integer, next_claim_at timestamptz)
language plpgsql security definer set search_path = public
as $$
declare
  p public.player_profiles%rowtype;
  new_streak integer;
  reward_credits integer;
  reward_xp integer := 25;
  reward_color text;
  reward_key_amount integer := 1;
  claim_day date;
begin
  select * into p from public.player_profiles where id = p_profile_id for update;
  if not found then raise exception 'Player profile not found'; end if;
  claim_day := (now() at time zone 'utc')::date;
  if p.daily_claimed_at is not null and (p.daily_claimed_at at time zone 'utc')::date = claim_day then
    raise exception 'Daily reward already claimed';
  end if;
  if p.daily_claimed_at is not null and (p.daily_claimed_at at time zone 'utc')::date = claim_day - 1 then
    new_streak := p.daily_streak + 1;
  else
    new_streak := 1;
  end if;
  reward_credits := least(1000, 250 + ((new_streak - 1) * 50));
  reward_color := case when new_streak % 7 = 0 then 'purple' else 'green' end;
  update public.player_profiles
    set daily_claimed_at = now(), daily_streak = new_streak,
        credits = credits + reward_credits, experience = experience + reward_xp,
        updated_at = now()
    where id = p_profile_id;
  insert into public.player_keys(player_id, green, purple, orange)
    values (p_profile_id, case when reward_color = 'green' then reward_key_amount else 0 end,
            case when reward_color = 'purple' then reward_key_amount else 0 end, 0)
    on conflict (player_id) do update set
      green = public.player_keys.green + excluded.green,
      purple = public.player_keys.purple + excluded.purple,
      updated_at = now();
  return query select new_streak, reward_credits, reward_color, reward_key_amount,
    reward_xp, date_trunc('day', now() + interval '1 day');
end;
$$;

create or replace function public.claim_level_reward(p_profile_id uuid)
returns table(level integer, credits_reward integer, already_claimed boolean)
language plpgsql security definer set search_path = public
as $$
declare
  p public.player_profiles%rowtype;
  current_level integer;
  reward integer;
begin
  select * into p from public.player_profiles where id = p_profile_id for update;
  if not found then raise exception 'Player profile not found'; end if;
  current_level := 1 + (p.experience / 100);
  if current_level <= 1 or current_level <= p.last_level_reward then
    return query select current_level, 0, true;
    return;
  end if;
  reward := 250 + (current_level * 100);
  update public.player_profiles
    set credits = credits + reward, last_level_reward = current_level, updated_at = now()
    where id = p_profile_id;
  return query select current_level, reward, false;
end;
$$;

create or replace function public.buy_key_transaction(p_profile_id uuid, p_color text, p_quantity integer)
returns table(new_credits bigint, new_key_quantity integer, total_cost integer)
language plpgsql security definer set search_path = public
as $$
declare
  price integer;
  current_credits bigint;
  current_keys integer;
  new_balance bigint;
  total integer;
begin
  if p_color not in ('green','purple','orange') or p_quantity is null or p_quantity <= 0 then
    raise exception 'Invalid key purchase';
  end if;
  price := case p_color when 'green' then 500 when 'purple' then 1500 when 'orange' then 4000 end;
  total := price * p_quantity;
  select credits into current_credits from public.player_profiles where id = p_profile_id for update;
  if current_credits is null then raise exception 'Player profile not found'; end if;
  if current_credits < total then raise exception 'Not enough credits'; end if;
  update public.player_profiles set credits = credits - total, updated_at = now()
    where id = p_profile_id returning credits into new_balance;
  insert into public.player_keys(player_id, green, purple, orange)
    values (p_profile_id,
      case when p_color = 'green' then p_quantity else 0 end,
      case when p_color = 'purple' then p_quantity else 0 end,
      case when p_color = 'orange' then p_quantity else 0 end)
    on conflict (player_id) do update set
      green = public.player_keys.green + excluded.green,
      purple = public.player_keys.purple + excluded.purple,
      orange = public.player_keys.orange + excluded.orange,
      updated_at = now();
  select case p_color when 'green' then green when 'purple' then purple when 'orange' then orange end
    into current_keys from public.player_keys where player_id = p_profile_id;
  return query select new_balance, current_keys, total;
end;
$$;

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
  if p_quantity is null or p_quantity <= 0 then raise exception 'Invalid quantity'; end if;
  select pp.quantity, wp.sell_price, wp.name into old_quantity, price, name_value
    from public.player_parts pp join public.weapon_parts wp on wp.id = pp.part_id
    where pp.player_id = p_profile_id and pp.part_id = p_part_id for update;
  if old_quantity is null or old_quantity < p_quantity then raise exception 'Not enough parts'; end if;
  remaining := old_quantity - p_quantity;
  update public.player_parts set quantity = remaining, updated_at = now()
    where player_id = p_profile_id and part_id = p_part_id;
  update public.player_profiles set credits = credits + (price * p_quantity), updated_at = now()
    where id = p_profile_id returning credits into new_credits;
  return query select price * p_quantity, name_value, remaining;
end;
$$;

create or replace function public.open_key_transaction(p_profile_id uuid, p_color text, p_part_id uuid)
returns table(new_key_quantity integer, new_part_quantity integer)
language plpgsql security definer set search_path = public
as $$
declare
  key_count integer;
  part_count integer;
  new_key integer;
  new_part integer;
begin
  if p_color not in ('green','purple','orange') then raise exception 'Invalid key color'; end if;
  select case p_color when 'green' then green when 'purple' then purple when 'orange' then orange end
    into key_count from public.player_keys where player_id = p_profile_id for update;
  if key_count is null or key_count < 1 then raise exception 'You do not have this key'; end if;
  new_key := key_count - 1;
  update public.player_keys set
    green = case when p_color = 'green' then new_key else green end,
    purple = case when p_color = 'purple' then new_key else purple end,
    orange = case when p_color = 'orange' then new_key else orange end,
    updated_at = now()
    where player_id = p_profile_id;
  insert into public.player_parts(player_id, part_id, quantity)
    values (p_profile_id, p_part_id, 1)
    on conflict (player_id, part_id) do update set quantity = public.player_parts.quantity + 1, updated_at = now()
    returning quantity into new_part;
  update public.player_profiles set total_boxes_opened = total_boxes_opened + 1,
    total_drops = total_drops + 1, experience = experience + 10, updated_at = now()
    where id = p_profile_id;
  return query select new_key, new_part;
end;
$$;

revoke all on function public.claim_daily_reward(uuid) from public, anon, authenticated;
revoke all on function public.claim_level_reward(uuid) from public, anon, authenticated;
revoke all on function public.buy_key_transaction(uuid,text,integer) from public, anon, authenticated;
revoke all on function public.sell_part_transaction(uuid,uuid,integer) from public, anon, authenticated;
revoke all on function public.open_key_transaction(uuid,text,uuid) from public, anon, authenticated;
grant execute on function public.claim_daily_reward(uuid) to service_role;
grant execute on function public.claim_level_reward(uuid) to service_role;
grant execute on function public.buy_key_transaction(uuid,text,integer) to service_role;
grant execute on function public.sell_part_transaction(uuid,uuid,integer) to service_role;
grant execute on function public.open_key_transaction(uuid,text,uuid) to service_role;
