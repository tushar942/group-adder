import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from config import GROUPS_FILE

LINK_RE = re.compile(
    r"(?:https?://)?(?:t\.me|telegram\.me|telegram\.dog)/[^\s<>\"')]+|@[A-Za-z0-9_]{4,}",
    re.IGNORECASE,
)

RESERVED_PATHS = {"c", "s", "addstickers", "addemoji", "addtheme", "proxy", "socks", "share", "iv", "bg"}


@dataclass(frozen=True)
class TargetLink:
    raw: str
    kind: str
    value: str
    start_param: str = ""

    def display(self) -> str:
        if self.kind == "invite":
            return f"https://t.me/+{self.value}"
        if self.kind == "bot" and self.start_param:
            return f"https://t.me/{self.value}?start={self.start_param}"
        return f"https://t.me/{self.value}"


def parse_target_link(raw_link: str) -> TargetLink | None:
    cleaned = raw_link.strip().rstrip(".,;:")
    if not cleaned:
        return None

    if cleaned.startswith("@"):
        uname = cleaned[1:]
        kind = "bot" if uname.lower().endswith("bot") else "public"
        return TargetLink(raw=cleaned, kind=kind, value=uname)

    if not cleaned.lower().startswith(("http://", "https://")):
        cleaned = "https://" + cleaned

    parsed = urlparse(cleaned)
    if parsed.netloc.lower() not in {"t.me", "telegram.me", "telegram.dog"}:
        return None

    path = parsed.path.strip("/")
    if not path:
        return None

    if path.startswith("+"):
        return TargetLink(raw=raw_link.strip(), kind="invite", value=path[1:].split("/")[0])

    if path.lower().startswith("joinchat/"):
        invite_hash = path.split("/", 1)[1].split("/")[0]
        return TargetLink(raw=raw_link.strip(), kind="invite", value=invite_hash)

    uname = path.split("/")[0].lstrip("@")
    if not uname or uname.lower() in RESERVED_PATHS:
        return None

    qs = parse_qs(parsed.query)
    start_param = qs.get("start", [""])[0]
    kind = "bot" if (start_param or uname.lower().endswith("bot")) else "public"
    return TargetLink(raw=raw_link.strip(), kind=kind, value=uname, start_param=start_param)


def extract_links_from_text(text: str) -> list[TargetLink]:
    seen = set()
    out = []
    for m in LINK_RE.finditer(text):
        t = parse_target_link(m.group(0))
        if not t:
            continue
        key = (t.kind, t.value.lower(), t.start_param)
        if key not in seen:
            seen.add(key)
            out.append(t)
    return out


def load_groups(path: Path = GROUPS_FILE) -> list[TargetLink]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return [TargetLink(**item) for item in data]
    except (json.JSONDecodeError, TypeError, KeyError):
        return []


def save_groups(targets: list[TargetLink], path: Path = GROUPS_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps([asdict(t) for t in targets], indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def add_groups(new_targets: list[TargetLink], path: Path = GROUPS_FILE) -> tuple[list[TargetLink], int]:
    existing = load_groups(path)
    seen = {(t.kind, t.value.lower(), t.start_param) for t in existing}
    added = 0
    for t in new_targets:
        key = (t.kind, t.value.lower(), t.start_param)
        if key not in seen:
            seen.add(key)
            existing.append(t)
            added += 1
    save_groups(existing, path)
    return existing, added


def clear_groups(path: Path = GROUPS_FILE) -> None:
    save_groups([], path)
