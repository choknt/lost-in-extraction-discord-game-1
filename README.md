# Lost In Extraction Discord Game 1

Discord game bot สำหรับสะสมชิ้นส่วนปืนจากการพูดคุยในเซิร์ฟเวอร์ โดยมี Supabase เป็นฐานข้อมูลและ Cloudinary เป็นที่เก็บรูปภาพปืน

## โปรเจกต์นี้ทำอะไร

- นับทุกข้อความของสมาชิก (รวมข้อความสั้นและข้อความสแปมตามที่กำหนด) ยกเว้นข้อความจากบอท
- ครบทุก 20 ข้อความ จะสุ่มดรอปชิ้นส่วนปืนหรือรางวัลโบนัส
- แสดงโปรไฟล์ผู้เล่นและความคืบหน้าการสะสม
- แสดงคลังชิ้นส่วนและจำนวนที่มี
- รองรับชิ้นส่วนซ้ำ และขายเป็นเครดิต
- รองรับกุญแจสีเขียว ม่วง และส้มสำหรับเปิดกล่องสุ่ม
- มีร้านค้าพื้นฐานสำหรับซื้อกุญแจและชิ้นส่วน
- เก็บข้อมูลเกมใน Supabase
- ใช้ URL รูปปืนจาก Cloudinary ใน Discord Embed

## คำสั่งหลัก

- `/profile [ผู้เล่น]` ดูโปรไฟล์
- `/inventory` ดูชิ้นส่วนในคลัง
- `/shop` ดูร้านค้า
- `/buy <สินค้า> [จำนวน]` ซื้อสินค้า
- `/sell <ชิ้นส่วน> [จำนวน]` ขายชิ้นส่วน
- `/open-key <green|purple|orange>` เปิดกุญแจ

คำสั่งตั้งค่าห้องสำหรับผู้ดูแลและระบบร้านค้าหมุนเวียนยังเป็นงานระยะถัดไปของ MVP นี้

## การติดตั้ง

1. สร้าง Discord Application และ Bot แล้วเปิด **Message Content Intent**
2. สร้างไฟล์ `.env` จาก `.env.example`
3. ใส่ Discord token, Supabase URL/key และ Cloudinary cloud name
4. รัน migration ใน `db/001_initial_schema.sql`
5. รัน `python scripts/seed_weapons.py` เพื่อเพิ่มปืนและชิ้นส่วน 6 ส่วนต่อปืน
6. ติดตั้ง dependencies: `pip install -r requirements.txt`
7. รันบอท: `python -m bot`

## หมายเหตุเรื่องรูปภาพ

รูปอาวุธชุดนี้นำเข้าจาก `https://lostinextraction.com/wiki` และเก็บไว้ใน Cloudinary ภายใต้โฟลเดอร์ `lost-in-extraction-discord-game-1/weapons` พร้อม metadata แหล่งที่มา โปรดตรวจสอบสิทธิ์การใช้งานก่อนเปิดบอทสาธารณะหรือใช้เชิงพาณิชย์

## โครงสร้าง

- `bot/` โค้ด Discord bot
- `db/` SQL schema
- `scripts/` สคริปต์ seed และงานดูแลข้อมูล
- `data/` ข้อมูลต้นทางปืนจาก Wiki
- `docs/` เอกสารออกแบบและ checklist ตรวจงาน

## สถานะ

นี่คือ MVP ที่เน้นระบบเกมหลักและความสามารถตรวจสอบได้ง่าย ยังควรเพิ่มระบบ cooldown/anti-abuse, transaction locking และ dashboard ก่อนใช้งานในเซิร์ฟเวอร์ขนาดใหญ่
