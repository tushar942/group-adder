import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

TEMP_DIR = BASE_DIR / "tmp_sessions"
TEMP_DIR.mkdir(parents=True, exist_ok=True)

GROUPS_FILE = DATA_DIR / "groups.json"

BOT_TOKEN = (os.getenv("bottoken") or os.getenv("bot_token") or os.getenv("BOT_TOKEN", "")).strip()
API_ID = int(os.getenv("apiid") or os.getenv("api_id") or os.getenv("API_ID", "0") or 0)
API_HASH = (os.getenv("apihash") or os.getenv("api_hash") or os.getenv("API_HASH", "")).strip()

_admins = (os.getenv("adminids") or os.getenv("admin_ids") or os.getenv("ADMIN_IDS", "")).strip()
ADMIN_IDS = {
    int(x.strip())
    for x in _admins.split(",")
    if x.strip().lstrip("-").isdigit()
}

JOIN_DELAY_MIN = float(os.getenv("joindelaymin") or os.getenv("join_delay_min") or os.getenv("JOIN_DELAY_MIN", "5"))
JOIN_DELAY_MAX = float(os.getenv("joindelaymax") or os.getenv("join_delay_max") or os.getenv("JOIN_DELAY_MAX", "10"))
MAX_FLOODWAIT_SECONDS = int(os.getenv("maxfloodwait") or os.getenv("max_floodwait_seconds") or os.getenv("MAX_FLOODWAIT_SECONDS", "60"))


def validate_config():
    errors = []
    if not BOT_TOKEN:
        errors.append("bottoken missing in .env")
    if API_ID <= 0:
        errors.append("apiid missing/invalid in .env")
    if not API_HASH:
        errors.append("apihash missing in .env")
    return errors
