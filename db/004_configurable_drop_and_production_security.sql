-- Make the message threshold configurable and restrict database access to the bot's
-- server-side service-role connection. SUPABASE_KEY must therefore be the Supabase
-- service_role key and must never be exposed to Discord or a client application.

drop function if exists public.increment_message_count(uuid);
drop function if exists public.increment_message_count(uuid, integer);

create or replace function public.increment_message_count(
  p_profile_id uuid,
  p_drop_every integer
)
returns table(new_count integer, reached_drop boolean)
language plpgsql
security definer
set search_path = public
as $$
declare c integer;
begin
  if p_drop_every is null or p_drop_every <= 0 then
    raise exception 'p_drop_every must be greater than zero';
  end if;

  update public.player_profiles
  set message_count = message_count + 1, updated_at = now()
  where id = p_profile_id
  returning message_count into c;

  return query select c, (c % p_drop_every = 0);
end;
$$;

-- Keep RLS as defense in depth, but prevent public API roles from accessing the
-- game tables. Supabase service_role bypasses RLS and is used only by the worker.
drop policy if exists weapons_bot_access on public.weapons;
drop policy if exists parts_bot_access on public.weapon_parts;
drop policy if exists profiles_bot_access on public.player_profiles;
drop policy if exists player_parts_bot_access on public.player_parts;
drop policy if exists player_keys_bot_access on public.player_keys;
drop policy if exists shop_bot_access on public.shop_items;
drop policy if exists tx_bot_access on public.game_transactions;
drop policy if exists guild_settings_bot_access on public.guild_settings;

revoke all on table public.weapons, public.weapon_parts, public.player_profiles,
  public.player_parts, public.player_keys, public.shop_items,
  public.game_transactions, public.guild_settings from anon, authenticated;

revoke all on function public.increment_message_count(uuid, integer)
  from public, anon, authenticated;
grant execute on function public.increment_message_count(uuid, integer)
  to service_role;
