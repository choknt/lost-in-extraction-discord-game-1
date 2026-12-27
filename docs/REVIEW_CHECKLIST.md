# Review checklist

## ทำแล้ว

- [x] สร้าง schema Supabase
- [x] Seed ปืนจาก Wiki 35 รายการ
- [x] Seed ชิ้นส่วน 6 ประเภทต่อปืน รวม 210 รายการ
- [x] อัปโหลดรูปปืน 35 รูปเข้า Cloudinary
- [x] เชื่อม image URL จาก Cloudinary ใน `weapons.image_url`
- [x] นับข้อความด้วย atomic database function
- [x] ทำโปรไฟล์ คลัง ดรอป ร้านค้า ซื้อกุญแจ และขายชิ้นส่วน
- [x] ตรวจ syntax ด้วย `compileall`

## ควรทำต่อก่อน production

- [ ] เปิด Message Content Intent ใน Discord Developer Portal
- [ ] ทดสอบคำสั่งในเซิร์ฟเวอร์จริงโดยใช้ test guild
- [ ] เพิ่มระบบเปิดกุญแจจริงและระบบ pity/guarantee
- [ ] เพิ่มการประกอบปืนเมื่อชิ้นส่วนครบ 6 ประเภท
- [ ] เปลี่ยนจาก policy `using (true)` เป็น RLS/RPC ที่จำกัดสิทธิ์
- [ ] ใช้ service-role key เฉพาะฝั่ง bot server และไม่ใส่ใน client
- [ ] เพิ่ม rate limit, retry, logging และ transaction locking
- [ ] ตรวจสิทธิ์การใช้รูปภาพจาก Wiki ก่อนเปิดสาธารณะ
- [ ] เพิ่ม automated tests สำหรับ drop probability และการซื้อขาย
