# Lost In Extraction Discord Game 1

An English-language Discord collectible game bot for collecting weapon parts through community conversations. Supabase stores game data, while Cloudinary stores weapon artwork.

## What this project does

The bot counts every message sent by a human member, including short messages and spam messages, while ignoring messages sent by bots. Every `DROP_EVERY_MESSAGES` counted messages trigger a randomized weapon-part drop. Players can inspect their profile and collection progress, keep duplicate parts, sell parts for credits, buy green, purple, and orange keys, and open keys for randomized parts. Game messages use Discord Components V2 layouts with Cloudinary artwork.

## Commands

- `/profile [user]` — View a player profile and collection progress.
- `/inventory` — View collected weapon parts.
- `/shop` — View the key shop.
- `/buy <color> [quantity]` — Buy green, purple, or orange keys.
- `/open-key <green|purple|orange>` — Open one key and receive a random part.
- `/sell <part> [quantity]` — Select a collected part with autocomplete and sell it for credits.
- `/set-drop-channel <channel>` — Configure the single announcement channel for weapon drops. Restricted to the configured game administrator.
- `/admin-add-credits <user> <amount>` — Add credits to a player. Game administrator only.
- `/admin-give-key <user> <color> <quantity>` — Give green, purple, or orange keys. Game administrator only.
- `/admin-give-part <user> <part> <quantity>` — Give a weapon part using autocomplete. Game administrator only.
- `/admin-reset-player <user> <confirm>` — Reset a player's parts, keys, credits, XP, and message progress. Requires `confirm: True`. Game administrator only.
- `/admin-view-player <user>` — View a private player summary. Game administrator only.

The current game administrator is Discord user ID `770227564442026024`. After deployment, that user should run `/set-drop-channel #your-drop-channel` once in the target server. Messages continue to be counted across the server, but drops are announced only in the configured channel.

## Local installation

1. Create a Discord Application and Bot, then enable **Message Content Intent**.
2. Copy `.env.example` to `.env`.
3. Set the Discord token, Supabase URL, Supabase **service-role key**, Cloudinary cloud name, `DROP_EVERY_MESSAGES`, and `DISCORD_ADMIN_USER_ID`. The service-role key must stay server-side and must never be committed or exposed to users.
4. Apply `db/001_initial_schema.sql`, `db/002_seed_weapons.sql`, and `db/004_configurable_drop_and_production_security.sql` to Supabase, or use the already provisioned project. Do not apply the old permissive `db/003_bot_mvp_policies.sql` in production.
5. Run `python scripts/seed_weapons.py` to seed 35 weapons and six parts per weapon.
6. Install dependencies with `pip install -r requirements.txt`.
7. Start the bot with `python -m bot`.

## Deploy on Render

This repository includes `render.yaml` for a Render Background Worker. Connect the GitHub repository to Render, create a Blueprint from the repository, and set the secret environment variables requested by the Blueprint. The worker runs `python -m bot` continuously and does not need an HTTP port.

## Artwork and attribution

The weapon artwork was imported from `https://lostinextraction.com/wiki` into the Cloudinary folder `lost-in-extraction-discord-game-1/weapons`, with source metadata and tags. Verify the website's artwork licensing and usage terms before operating a public or commercial community bot.

## Repository structure

- `bot/` — Discord bot code and game logic.
- `db/` — Supabase schema, policies, and seed SQL.
- `scripts/` — Data seeding and maintenance scripts.
- `data/` — Source weapon catalog extracted from the Wiki.
- `docs/` — Project explanation and review checklist.

## Contributors

- Kiattisak Namthong — Project owner.
- Manus — Development assistant and implementation contributor.

## Status

This is an MVP focused on the core game loop. Before operating at large scale, add stricter RLS/RPC permissions, anti-abuse controls, transaction locking, retries, monitoring, automated tests, and a web dashboard.
