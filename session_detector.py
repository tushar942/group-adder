import base64
import sqlite3
from pathlib import Path
from telethon.sessions import StringSession


def detect_session_kind(session_path: Path) -> str:
    if not session_path.is_file():
        return "unknown"

    conn = None
    try:
        conn = sqlite3.connect(f"file:{session_path}?mode=ro", uri=True)
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = {row[0] for row in cur.fetchall()}

        if "sessions" not in tables:
            return "unknown"

        cur.execute("PRAGMA table_info(sessions)")
        cols = {row[1] for row in cur.fetchall()}

        if "peers" in tables or {"user_id", "api_id", "is_bot"}.issubset(cols):
            return "pyrogram"
        if "entities" in tables or {"server_address", "port"}.issubset(cols):
            return "telethon"
        return "unknown"
    except sqlite3.Error:
        return "unknown"
    finally:
        if conn:
            conn.close()


def detect_string_session_kind(raw: str) -> str:
    s = raw.strip()
    if len(s) < 100 or " " in s or "t.me/" in s.lower():
        return "unknown"

    if s.startswith("1"):
        try:
            ss = StringSession(s)
            if ss.auth_key is not None and ss.dc_id:
                return "telethon"
        except Exception:
            pass

    try:
        padded = s + "=" * (-len(s) % 4)
        decoded = base64.urlsafe_b64decode(padded)
        if len(decoded) >= 250:
            return "pyrogram"
    except Exception:
        pass

    return "unknown"


def extract_string_sessions(text: str) -> list[tuple[str, str]]:
    sessions = []
    seen = set()
    for idx, line in enumerate(text.splitlines(), start=1):
        val = line.strip()
        if not val or val in seen:
            continue
        kind = detect_string_session_kind(val)
        if kind != "unknown":
            seen.add(val)
            sessions.append((f"string_{idx}", val))
    return sessions
