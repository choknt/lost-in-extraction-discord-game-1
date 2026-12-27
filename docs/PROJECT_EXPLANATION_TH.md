# คำอธิบายโปรเจกต์สำหรับตรวจงาน

## เป้าหมาย

โปรเจกต์นี้เป็น Discord collectible game ผู้เล่นส่งข้อความในเซิร์ฟเวอร์แล้วระบบนับทุกข้อความที่มาจากสมาชิก เมื่อครบ 20 ข้อความจะสุ่มให้ชิ้นส่วนปืน ผู้เล่นสะสมชิ้นส่วนซ้ำได้ ขายเป็นเครดิตได้ และใช้เครดิตซื้อชิ้นส่วนหรือกุญแจสีเขียว ม่วง และส้มเพื่อเปิดกล่องสุ่ม

## การทำงานหลัก

`on_message` รับทุกข้อความ ยกเว้นข้อความจากบอท จากนั้นสร้างหรือโหลด `player_profiles` ตามคู่ `guild_id + discord_user_id` แล้วเพิ่มตัวนับข้อความแบบ atomic ผ่านฟังก์ชัน `increment_message_count` เมื่อจำนวนหารด้วย 20 ลงตัว จึงเรียก drop engine เพื่อสุ่ม `weapon_parts` และเพิ่มจำนวนใน `player_parts` พร้อมบันทึก `game_transactions`

## รูปแบบข้อมูล

มีปืน 35 กระบอกจาก Lost In Extraction Wiki แต่ละปืนถูกแตกเป็นชิ้นส่วนเกม 6 ประเภท ได้แก่ barrel, frame, bolt, magazine, stock และ sight รวมประมาณ 210 ชิ้นส่วน ปืนมี rarity 1–5 ซึ่ง map เป็น Common, Uncommon, Rare, Epic และ Legendary ส่วนสีของกุญแจใช้ green, purple และ orange

## Cloudinary

รูปปืนถูกนำเข้า Cloudinary ที่โฟลเดอร์ `lost-in-extraction-discord-game-1/weapons` โดยใช้ slug เป็น public ID เช่น `ak12` และ `hk416` ใน metadata มี source URL ของ Wiki เพื่อให้ตรวจสอบย้อนกลับได้ บอทใช้ `secure_url` ใน Embed และฐานข้อมูลเก็บ image_url

## Supabase

Supabase เก็บข้อมูลถาวรทั้งหมด ได้แก่ weapons, weapon_parts, player_profiles, player_parts, player_keys, shop_items, game_transactions และ guild_settings การนับข้อความใช้ SQL function เพื่อให้การเพิ่มตัวนับเป็น atomic มากกว่าการอ่านแล้วเขียนจากโค้ดสองขั้นตอน

## สิ่งที่ควรตรวจต่อ

ควรตรวจสิทธิ์การใช้งานรูปภาพก่อนเปิดบอทสาธารณะ ตรวจว่า Discord Bot เปิด Message Content Intent แล้ว เพิ่มระบบ rate limit/anti-abuse สำหรับเซิร์ฟเวอร์ใหญ่ เพิ่ม transaction locking สำหรับการซื้อขาย และทำ RLS policies ที่รัดกุมก่อนใช้ key ที่เปิดให้ผู้ใช้ทั่วไปเข้าถึงฐานข้อมูล
