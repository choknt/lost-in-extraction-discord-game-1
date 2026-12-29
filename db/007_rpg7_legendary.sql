-- Make the existing RPG-7 collection the Legendary weapon set used by Orange Keys.
update public.weapons set rarity = 5 where slug = 'rpg7';
update public.weapon_parts set rarity = 5 where weapon_id = (select id from public.weapons where slug = 'rpg7');
