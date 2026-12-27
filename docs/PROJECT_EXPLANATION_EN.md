# Project explanation for review

## Goal

This project is an English-language Discord collectible game. The bot counts every message sent by a human member in a server. Every 20 messages produces a randomized weapon-part drop. Players can keep duplicate parts, sell them for credits, buy colored keys, and open keys for more randomized parts.

## Core flow

`on_message` receives every message except bot messages. It creates or loads a `player_profiles` row for the `(guild_id, discord_user_id)` pair and increments the message counter through the atomic `increment_message_count` database function. When the counter reaches a multiple of 20, the drop engine selects a `weapon_parts` row, increments the player's inventory, and records a `game_transactions` event.

## Catalog

The catalog contains 35 weapons from the Lost In Extraction Wiki. Each weapon is represented by six game parts: barrel, frame, bolt, magazine, stock, and sight. This creates 210 collectible part records. Weapon rarity is stored as levels 1–5 and mapped to Common, Uncommon, Rare, Epic, and Legendary.

## Cloudinary

The 35 weapon icons are stored under `lost-in-extraction-discord-game-1/weapons`. The slug is used as the Cloudinary public ID, such as `ak12` and `hk416`. Each asset has source context and tags pointing back to the Wiki. Supabase stores the stable Cloudinary delivery URL in `weapons.image_url` and `weapon_parts.image_url`.

## Supabase

Supabase stores `weapons`, `weapon_parts`, `player_profiles`, `player_parts`, `player_keys`, `shop_items`, `game_transactions`, and `guild_settings`. The message counter is updated atomically in SQL rather than using an unsafe read-then-write sequence.

## Render deployment

The repository contains `render.yaml` defining a Background Worker. Render installs `requirements.txt` and starts `python -m bot`. Discord bots are a good fit for a worker because they maintain a long-running Gateway connection and do not need to receive HTTP traffic.

## Review risks and next steps

The current MVP policy uses broad access for the server-side bot key so the connected anon key can operate during testing. Production should replace this with a service-role key kept only in the worker or with narrowly scoped security-definer RPC functions and strict RLS. Add rate limits, retries, transaction locking, monitoring, automated tests, a complete weapon assembly flow, and a rotating shop before large public deployment. Confirm artwork permissions before commercial or public use.
