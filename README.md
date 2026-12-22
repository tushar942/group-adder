

## Yeh kaise work karta hai

1. **Target links save karna (`storage.py`)**
   - Bot par `/setgroups <links>` bhejein ya links wali `.txt` file upload karein (aur links add karne ke liye `/addgroups`, dekhne ke liye `/listgroups`, aur clear karne ke liye `/cleargroups`).
   - Saare links `data/groups.json` mein save hote hain aur automatically 3 categories mein parse hote hain:
     - **Public group/channel:** `t.me/username` ya `@username`
     - **Private invite link:** `t.me/+hash` ya `t.me/joinchat/hash`
     - **Verification bot:** `t.me/BotName` ya `t.me/BotName?start=...`

2. **`.zip` upload aur extraction (`bot.py`)**
   - `.session` files ki `.zip` bhejne par bot `tmp_sessions/` mein ek temporary folder bana kar saari `.session` files extract karta hai.

3. **Telethon vs Pyrogram auto-detection (`session_detector.py`)**
   - Har `.session` file ka SQLite schema check hota hai — Pyrogram format par `PyrogramRunner` aur Telethon format par `TelethonRunner` automatically select hota hai.

4. **Groups join aur bot verification (`joiner.py`)**
   - **Normal groups/channels:** Session seedha join karta hai (already joined, join request sent, aur FloodWait handle hota hai).
   - **Verification bots:** Bot ko `/start` bhejta hai -> inline URL buttons mein diye gaye channels join karta hai -> Verify button click karta hai -> agar Verify ke baad koi naya group link aata hai toh use bhi join kar leta hai.
   - **Rate-limit protection:** Har target ke beech `joindelaymin`–`joindelaymax` seconds ka random delay lagta hai, aur `maxfloodwait` ke andar ka FloodWait aane par automatically wait karke retry karta hai.

5. **Live status, report aur cleanup (`bot.py`)**
   - Chalte waqt bot ek hi message edit karke live progress dikhata hai.
   - Kaam poora hone par summary dikhata hai, detailed `Joinreport.txt` file bhejta hai, aur temporary `.session` files delete kar deta hai.

## Setup

```powershell
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

`.env` mein values set karein:
- `bottoken` — `@BotFather` se
- `apiid`, `apihash` — `my.telegram.org` se
- `adminids` — optional, comma-separated user IDs
- `joindelaymin`, `joindelaymax`, `maxfloodwait` — delay aur FloodWait limits

Run:
```powershell
python bot.py
```

## Bot commands
- `/setgroups <links>` — target links save karein (purani list replace hogi)
- `/addgroups <links>` — existing list mein links add karein
- `/listgroups` — saved links dekhein
- `/cleargroups` — list clear karein
- `.txt` file bhejne par: agar usmein group links hain toh save ho jaate hain (caption mein `add` likhne par append honge), aur agar string sessions (Telethon/Pyrogram) hain toh join job run hota hai
- `.zip` file bhejne par saari `.session` files run hoti hain aur end mein `Joinreport.txt` milta hai
