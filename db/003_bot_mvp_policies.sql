-- MVP-only policy: the bot currently uses a server-side Supabase key configured in .env.
-- Tighten these policies or switch to a service-role key kept only on the bot server before public production use.
drop policy if exists weapons_bot_access on public.weapons;
drop policy if exists parts_bot_access on public.weapon_parts;
drop policy if exists profiles_bot_access on public.player_profiles;
drop policy if exists player_parts_bot_access on public.player_parts;
drop policy if exists player_keys_bot_access on public.player_keys;
drop policy if exists shop_bot_access on public.shop_items;
drop policy if exists tx_bot_access on public.game_transactions;
drop policy if exists guild_settings_bot_access on public.guild_settings;
create policy weapons_bot_access on public.weapons for all to anon, authenticated using (true) with check (true);
create policy parts_bot_access on public.weapon_parts for all to anon, authenticated using (true) with check (true);
create policy profiles_bot_access on public.player_profiles for all to anon, authenticated using (true) with check (true);
create policy player_parts_bot_access on public.player_parts for all to anon, authenticated using (true) with check (true);
create policy player_keys_bot_access on public.player_keys for all to anon, authenticated using (true) with check (true);
create policy shop_bot_access on public.shop_items for all to anon, authenticated using (true) with check (true);
create policy tx_bot_access on public.game_transactions for all to anon, authenticated using (true) with check (true);
create policy guild_settings_bot_access on public.guild_settings for all to anon, authenticated using (true) with check (true);
grant select, insert, update, delete on all tables in schema public to anon;
grant execute on function public.increment_message_count(uuid) to anon, authenticated;
