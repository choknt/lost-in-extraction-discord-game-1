# Lost In Extraction Discord Game 1

An English-language Discord collectible game bot for collecting weapon parts through community conversations. Supabase stores game data, while Cloudinary stores weapon artwork.

## What this project does

The bot counts every message sent by a human member, including short messages and spam messages, while ignoring messages sent by bots. Every `DROP_EVERY_MESSAGES` counted messages trigger a randomized weapon-part drop. Players can inspect their profile and collection progress, keep duplicate parts, sell duplicate parts for credits, buy Common (green), Epic (purple), and Legendary (orange) keys, open multiple boxes at once, and assemble weapons after collecting all six unique parts. Game messages use Discord Components V2 layouts with Cloudinary artwork.

## Commands

- `/profile [user]` — View a player profile and collection progress.
- `/inventory` — View collected weapon parts grouped by rarity with Previous/Next buttons.
- `/collection` — View every weapon grouped by rarity with Previous/Next buttons.
- `/assemble` — Register every weapon for which all six unique parts have been collected.
- `/leaderboard [kind] [page]` — Rank players by drops, messages, credits, or unique collected parts.
- `/help` — View the player guide and available commands.
- `/daily` — Claim a daily Credits, key, and XP reward.
- `/shop` — Select a key and use quantity buttons: +1, +10, +100, or +1,000.
- `/buy <color> [quantity]` — Buy Common, Epic, or Legendary keys with Discord choices.
- `/extraction` — Enter an extraction zone with an assembled weapon and search for future-use Loot.
- `/loot` — View Loot collected from successful extraction runs.
- `/market` — Use one Components V2 menu to buy from players, sell Loot to the system, create or cancel listings, and view trade history using Salvage Marks. Buy from Players supports name search, rarity filters, price sorting, expiry sorting, pagination, and visible expiry time. System Sale pays 70% of the Marketplace floor; player listings are limited to 10 active listings and expire after 24 hours. Player-to-player sales charge the seller a 7% tax.
- `/extraction-history` — View recent successful and failed extraction runs with pagination.
- `/open-key` — Select a key and open 1, 5, 10, 100, or 1,000 boxes; rewards are listed together.
- `/sell` — Select duplicate parts and choose a sale quantity with buttons.
- `/set-drop-channel <channel>` — Configure the single announcement channel for weapon drops. Restricted to the configured game administrator.
- `/set-drop-rate <messages>` — Configure the message threshold for this server. Game administrator only.
- `/set-drops-enabled <enabled>` — Enable or disable counting and drops for this server. Game administrator only.
- `/game-settings` — View the current drop configuration privately.
- `/admin-add-credits <user> <amount>` — Add credits to a player. Game administrator only.
- `/admin-give-key <user> <color> <quantity>` — Give green, purple, or orange keys. Game administrator only.
- `/admin-give-part <user> <part> <quantity>` — Give a weapon part using autocomplete. Game administrator only.
- `/admin-reset-player <user> <confirm>` — Reset a player's parts, keys, credits, XP, and message progress. Requires `confirm: True`. Game administrator only.
- `/admin-view-player <user>` — View a private player summary. Game administrator only.
- `/admin-market-audit` — View current server-wide Salvage Marks, active listing value, trade volume, and collected seller tax without creating Ledger records. Game administrator only.

The current game administrator is Discord user ID `770227564442026024`. After deployment, that user should run `/set-drop-channel #your-drop-channel` once in the target server. Messages continue to be counted across the server, but drops are announced only in the configured channel.

## Local installation

1. Create a Discord Application and Bot, then enable **Message Content Intent**.
2. Copy `.env.example` to `.env`.
3. Set the Discord token, Supabase URL, Supabase **service-role key**, Cloudinary cloud name, `DROP_EVERY_MESSAGES`, and `DISCORD_ADMIN_USER_ID`. The service-role key must stay server-side and must never be committed or exposed to users.
4. Apply migrations in order: `db/001_initial_schema.sql`, `db/002_seed_weapons.sql`, `db/004_configurable_drop_and_production_security.sql`, `db/005_rewards_settings_transactions.sql`, `db/006_assembled_weapons_batch_open.sql`, `db/007_rpg7_legendary.sql`, `db/008_grant_assembled_weapons_service_role.sql`, `db/009_mixed_key_loot_pools.sql`, `db/010_preserve_original_part.sql`, `db/011_atomic_rewards_and_collection_leaderboard.sql`, `db/012_cap_level_rewards.sql`, `db/013_loot_catalog.sql`, `db/014_extraction.sql`, `db/015_extraction_daily_limit.sql`, `db/016_marketplace.sql`, `db/017_marketplace_price_floor.sql`, `db/018_marketplace_quantity_message.sql`, `db/019_marketplace_listing_message.sql`, `db/020_system_sale_price_floor.sql`, `db/021_marketplace_economy_and_expiry.sql`, `db/022_system_sale_seventy_percent.sql`, `db/023_expired_listing_returns.sql`, and `db/024_expire_due_listings.sql`. The provisioned project has the daily limit, Marketplace, dynamic price floor, validation messages, 70% System Sale, listing cap, listing expiry, automatic Loot return on expiry, global due-listing cleanup, and 7% player-sale tax migrations applied. Do not apply the old permissive `db/003_bot_mvp_policies.sql` in production.
5. Run `python scripts/seed_weapons.py` to seed 35 weapons and six parts per weapon, then run `python scripts/seed_loot.py` to seed the 62-item Wiki loot catalog. Loot catalog items are stored for future features only; they are not weapon drops.
6. Install dependencies with `pip install -r requirements.txt`.
7. Start the bot with `python -m bot`.

## Deploy on Render

This repository runs as a Render Web Service with `python main.py`. The service exposes `/health` for an external cron monitor while the Discord Gateway connection remains active.

## Artwork and attribution

The weapon artwork was imported from `https://lostinextraction.com/wiki` into the Cloudinary folder `lost-in-extraction-discord-game-1/weapons`, with source metadata and tags. Verify the website's artwork licensing and usage terms before operating a public or commercial community bot.

## Repository structure

- `bot/` — Discord bot code and game logic.
- `db/` — Supabase schema, policies, and seed SQL.
- `scripts/` — Data seeding and maintenance scripts.
- `data/` — Source weapon and future loot catalogs extracted from the Wiki.
- `docs/` — Project explanation and review checklist.

## Contributors

- Kiattisak Namthong — Project owner.
- Manus — Development assistant and implementation contributor.
- Claude (Anthropic) — AI assistant, code review, and feedback contributor.

## Status

The project includes transactional purchase, sell, and key-opening RPCs, daily rewards, level rewards, collection pages, leaderboards, a separate 62-item Wiki loot catalog, an Extraction system with five risk zones, a ten-run daily limit, paginated run history, Salvage Marks, and a transactional Loot Marketplace with a 7% seller tax and dynamic price floors based on Loot value and rarity. System Sale pays 70% of that dynamic floor: Diamond, with a Wiki value of 1,000,000, sells to the system for 70,000 Salvage Marks per item. Player listings support pagination, are limited to 10 active listings per seller, and expire after 24 hours; due listings are cleaned up before inventory and marketplace reads, and remaining Loot is returned without creating an extra ledger row. The current message and key drop system remains weapon-parts only; Loot is awarded only by successful Extraction runs.
