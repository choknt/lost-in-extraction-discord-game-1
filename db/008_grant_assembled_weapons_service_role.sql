-- The bot uses the Supabase service-role key and needs full access to maintain assembled weapons.
grant select, insert, update, delete on table public.assembled_weapons to service_role;
