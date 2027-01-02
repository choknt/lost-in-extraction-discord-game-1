-- Daily extraction limit and run counters.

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
  loot_quantity integer,
  daily_runs integer,
  daily_limit integer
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
  roll integer;
begin
  select * into zone_row
    from public.extraction_zones
   where slug = p_zone_slug and active = true;
  if not found then raise exception 'Extraction zone not found'; end if;

  select * into p from public.player_profiles where id = p_profile_id for update;
  if not found then raise exception 'Player profile not found'; end if;

  select count(*)::integer into daily_runs_value
    from public.extraction_runs
   where player_id = p_profile_id
     and created_at >= date_trunc('day', now());
  if daily_runs_value >= daily_limit_value then
    raise exception 'Daily extraction limit reached (%/%). Try again tomorrow', daily_runs_value, daily_limit_value;
  end if;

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

  daily_runs_value := daily_runs_value + 1;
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
    case when did_extract then new_loot_quantity else 0 end,
    daily_runs_value,
    daily_limit_value;
end;
$$;

revoke all on function public.run_extraction(uuid, uuid, text) from public, anon, authenticated;
grant execute on function public.run_extraction(uuid, uuid, text) to service_role;
