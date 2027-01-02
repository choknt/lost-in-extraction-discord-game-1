-- Clean up every due Marketplace listing and return remaining Loot.
-- Expiry cleanup does not create Salvage Marks Ledger rows.

create or replace function public.expire_due_listings()
returns void
language plpgsql security definer set search_path = public
as $$
declare
  listing_row record;
begin
  for listing_row in
    select id
      from public.marketplace_listings
     where status = 'active'
       and expires_at <= now()
     for update skip locked
  loop
    perform public.expire_marketplace_listing(listing_row.id);
  end loop;
end;
$$;

revoke all on function public.expire_due_listings() from public, anon, authenticated;
grant execute on function public.expire_due_listings() to service_role;
