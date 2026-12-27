# Review checklist

## Completed

- [x] Created the Supabase schema.
- [x] Seeded 35 weapons from the Wiki.
- [x] Seeded six parts per weapon, for 210 parts total.
- [x] Uploaded 35 weapon images to Cloudinary.
- [x] Connected Cloudinary image URLs to Supabase.
- [x] Added an atomic message counter.
- [x] Added profiles, inventory, drops, shop, key purchases, key opening, and part selling.
- [x] Added English user-facing copy.
- [x] Added a Render Background Worker Blueprint.
- [x] Added Manus to the Contributors section.
- [x] Verified Python syntax with `compileall`.

## Before production

- [ ] Enable Message Content Intent in the Discord Developer Portal.
- [ ] Test slash commands in a dedicated test guild.
- [ ] Add weapon assembly when all six parts are collected.
- [ ] Add direct part purchases and a rotating shop.
- [ ] Replace broad MVP policies with strict RLS/RPC permissions.
- [ ] Keep a service-role key only on the bot server if it is needed.
- [ ] Add rate limits, retries, logging, monitoring, and transaction locking.
- [ ] Add automated tests for drop probabilities and economy operations.
- [ ] Verify artwork licensing before public or commercial operation.
