import asyncio
import logging
import random
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pyrogram import Client as PyrogramClient, errors as pyro_errors
from telethon import TelegramClient, errors as tl_errors, functions as tl_functions
from telethon.sessions import StringSession

from config import API_HASH, API_ID, JOIN_DELAY_MAX, JOIN_DELAY_MIN, MAX_FLOODWAIT_SECONDS
from session_detector import detect_session_kind, detect_string_session_kind
from storage import TargetLink, extract_links_from_text, parse_target_link

log = logging.getLogger(__name__)

SKIP_BUTTON_KEYWORDS = ("rule", "faq", "support", "help", "contact", "terms", "privacy")
VERIFY_KEYWORDS = ("verify", "check", "joined", "done", "confirm", "continue", "submit", "✅")


@dataclass
class BotButton:
    text: str
    url: str | None = None
    callback_data: bytes | str | None = None
    raw: Any = None


@dataclass
class BotMessage:
    text: str
    msg_id: int = 0
    buttons: list[BotButton] = field(default_factory=list)
    raw: Any = None


@dataclass
class JoinOutcome:
    target: str
    status: str
    detail: str = ""


@dataclass
class SessionReport:
    session_name: str
    kind: str
    account_label: str
    outcomes: list[JoinOutcome] = field(default_factory=list)
    error: str = ""


async def _sleep_between_joins():
    await asyncio.sleep(random.uniform(JOIN_DELAY_MIN, max(JOIN_DELAY_MIN, JOIN_DELAY_MAX)))


class TelethonRunner:
    kind = "telethon"

    def __init__(self, session_source: Path | str):
        if isinstance(session_source, Path):
            self.client = TelegramClient(str(session_source), API_ID, API_HASH)
        else:
            self.client = TelegramClient(StringSession(session_source), API_ID, API_HASH)

    async def start(self) -> str:
        await self.client.connect()
        if not await self.client.is_user_authorized():
            raise RuntimeError("Session logged out / unauthorized")
        me = await self.client.get_me()
        if getattr(me, "username", None):
            return f"@{me.username}"
        return getattr(me, "phone", None) or str(me.id)

    async def stop(self):
        await self.client.disconnect()

    async def _call(self, fn):
        try:
            return await fn()
        except tl_errors.FloodWaitError as e:
            if e.seconds <= MAX_FLOODWAIT_SECONDS:
                await asyncio.sleep(e.seconds + 2)
                return await fn()
            raise

    async def join_target(self, target: TargetLink) -> tuple[str, str]:
        try:
            if target.kind == "invite":
                await self._call(lambda: self.client(tl_functions.messages.ImportChatInviteRequest(target.value)))
            else:
                await self._call(lambda: self.client(tl_functions.channels.JoinChannelRequest(target.value)))
            return "joined", "Joined"
        except tl_errors.UserAlreadyParticipantError:
            return "already_joined", "Already a member"
        except tl_errors.InviteRequestSentError:
            return "joined", "Join request sent"
        except (tl_errors.InviteHashExpiredError, tl_errors.InviteHashInvalidError):
            return "failed", "Invalid or expired invite link"
        except (tl_errors.UsernameNotOccupiedError, tl_errors.UsernameInvalidError):
            return "failed", "Username not found / invalid"
        except tl_errors.ChannelsTooMuchError:
            return "failed", "Account joined too many channels"
        except tl_errors.FloodWaitError as e:
            return "floodwait", f"FloodWait {e.seconds}s"
        except Exception as e:
            return "failed", str(e)

    def _wrap_msg(self, msg) -> BotMessage:
        btns = []
        if getattr(msg, "buttons", None):
            for row in msg.buttons:
                for b in row:
                    btns.append(
                        BotButton(
                            text=getattr(b, "text", "") or "",
                            url=getattr(b, "url", None),
                            callback_data=getattr(b, "data", None),
                            raw=b,
                        )
                    )
        return BotMessage(text=msg.raw_text or "", msg_id=msg.id, buttons=btns, raw=msg)

    async def wait_for_new_message(self, bot_username: str, after_msg_id: int, timeout_s: float = 10.0) -> BotMessage | None:
        entity = await self.client.get_entity(bot_username)
        steps = max(1, int(timeout_s / 1.5))
        for _ in range(steps):
            await asyncio.sleep(1.5)
            msgs = await self.client.get_messages(entity, limit=5)
            for m in msgs:
                if m.id > after_msg_id and not m.out:
                    return self._wrap_msg(m)
        return None

    async def start_bot(self, bot_username: str, start_param: str) -> BotMessage | None:
        cmd = f"/start {start_param}".strip() if start_param else "/start"
        entity = await self.client.get_entity(bot_username)
        sent = await self.client.send_message(entity, cmd)
        return await self.wait_for_new_message(bot_username, sent.id, timeout_s=9.0)

    async def click_verify(self, bot_msg: BotMessage, btn: BotButton, bot_username: str) -> BotMessage | None:
        if btn.raw is not None:
            await btn.raw.click()
        elif btn.callback_data is not None:
            await bot_msg.raw.click(data=btn.callback_data)

        await asyncio.sleep(2.5)
        entity = await self.client.get_entity(bot_username)
        msgs = await self.client.get_messages(entity, limit=3)
        for m in msgs:
            if not m.out:
                return self._wrap_msg(m)
        return None


class PyrogramRunner:
    kind = "pyrogram"

    def __init__(self, session_source: Path | str):
        if isinstance(session_source, Path):
            self.client = PyrogramClient(
                name=session_source.stem,
                api_id=API_ID,
                api_hash=API_HASH,
                workdir=str(session_source.parent),
                no_updates=True,
            )
        else:
            self.client = PyrogramClient(
                name=f"mem_{uuid.uuid4().hex[:8]}",
                api_id=API_ID,
                api_hash=API_HASH,
                session_string=session_source,
                in_memory=True,
                no_updates=True,
            )

    async def start(self) -> str:
        await self.client.start()
        me = await self.client.get_me()
        if getattr(me, "username", None):
            return f"@{me.username}"
        return getattr(me, "phone_number", None) or str(me.id)

    async def stop(self):
        try:
            await self.client.stop()
        except Exception as e:
            log.debug("pyrogram stop error: %s", e)

    async def _call(self, fn):
        try:
            return await fn()
        except pyro_errors.FloodWait as e:
            wait_s = int(getattr(e, "value", 0) or 0)
            if wait_s <= MAX_FLOODWAIT_SECONDS:
                await asyncio.sleep(wait_s + 2)
                return await fn()
            raise

    async def join_target(self, target: TargetLink) -> tuple[str, str]:
        chat_id = f"https://t.me/+{target.value}" if target.kind == "invite" else target.value
        try:
            await self._call(lambda: self.client.join_chat(chat_id))
            return "joined", "Joined"
        except pyro_errors.UserAlreadyParticipant:
            return "already_joined", "Already a member"
        except pyro_errors.InviteRequestSent:
            return "joined", "Join request sent"
        except (pyro_errors.InviteHashExpired, pyro_errors.InviteHashInvalid):
            return "failed", "Invalid or expired invite link"
        except (pyro_errors.UsernameNotOccupied, pyro_errors.UsernameInvalid):
            return "failed", "Username not found / invalid"
        except pyro_errors.ChannelsTooMuch:
            return "failed", "Account joined too many channels"
        except pyro_errors.FloodWait as e:
            wait_s = int(getattr(e, "value", 0) or 0)
            return "floodwait", f"FloodWait {wait_s}s"
        except Exception as e:
            return "failed", str(e)

    def _wrap_msg(self, msg) -> BotMessage:
        btns = []
        markup = getattr(msg, "reply_markup", None)
        kb = getattr(markup, "inline_keyboard", None) if markup else None
        if kb:
            for row in kb:
                for b in row:
                    btns.append(
                        BotButton(
                            text=getattr(b, "text", "") or "",
                            url=getattr(b, "url", None),
                            callback_data=getattr(b, "callback_data", None),
                            raw=b,
                        )
                    )
        return BotMessage(text=msg.text or msg.caption or "", msg_id=msg.id, buttons=btns, raw=msg)

    async def wait_for_new_message(self, bot_username: str, after_msg_id: int, timeout_s: float = 10.0) -> BotMessage | None:
        steps = max(1, int(timeout_s / 1.5))
        for _ in range(steps):
            await asyncio.sleep(1.5)
            async for m in self.client.get_chat_history(bot_username, limit=5):
                if m.id > after_msg_id and not m.outgoing:
                    return self._wrap_msg(m)
        return None

    async def start_bot(self, bot_username: str, start_param: str) -> BotMessage | None:
        cmd = f"/start {start_param}".strip() if start_param else "/start"
        sent = await self.client.send_message(bot_username, cmd)
        return await self.wait_for_new_message(bot_username, sent.id, timeout_s=9.0)

    async def click_verify(self, bot_msg: BotMessage, btn: BotButton, bot_username: str) -> BotMessage | None:
        if btn.callback_data is not None:
            try:
                await self.client.request_callback_answer(
                    chat_id=bot_username,
                    message_id=bot_msg.raw.id,
                    callback_data=btn.callback_data,
                )
            except Exception:
                pass

        await asyncio.sleep(2.5)
        async for m in self.client.get_chat_history(bot_username, limit=3):
            if not m.outgoing:
                return self._wrap_msg(m)
        return None


def _pick_verify_button(buttons: list[BotButton]) -> BotButton | None:
    cb_buttons = [b for b in buttons if b.callback_data is not None]
    if not cb_buttons:
        return None
    for b in cb_buttons:
        if any(kw in b.text.lower() for kw in VERIFY_KEYWORDS):
            return b
    return cb_buttons[-1]


def _extract_joinable_urls(bot_msg: BotMessage, seen_urls: set[str]) -> list[TargetLink]:
    targets = []
    for b in bot_msg.buttons:
        if not b.url:
            continue
        if any(kw in b.text.lower() for kw in SKIP_BUTTON_KEYWORDS):
            continue
        parsed = parse_target_link(b.url)
        if parsed and parsed.kind != "bot" and parsed.display().lower() not in seen_urls:
            seen_urls.add(parsed.display().lower())
            targets.append(parsed)

    for parsed in extract_links_from_text(bot_msg.text):
        if parsed.kind != "bot" and parsed.display().lower() not in seen_urls:
            seen_urls.add(parsed.display().lower())
            targets.append(parsed)

    return targets


async def _handle_bot_flow(runner, target: TargetLink) -> JoinOutcome:
    try:
        bot_msg = await runner.start_bot(target.value, target.start_param)
        if not bot_msg:
            return JoinOutcome(target.display(), "failed", "No reply from bot")

        joined_channels = []
        seen_urls = set()

        for parsed in _extract_joinable_urls(bot_msg, seen_urls):
            st, _ = await runner.join_target(parsed)
            if st in {"joined", "already_joined"}:
                joined_channels.append(parsed.display())
            await asyncio.sleep(2)

        verify_msg = bot_msg
        verify_btn = _pick_verify_button(bot_msg.buttons)

        if verify_btn is None:
            new_msg = await runner.wait_for_new_message(target.value, bot_msg.msg_id, timeout_s=10.0)
            if new_msg:
                verify_msg = new_msg
                for parsed in _extract_joinable_urls(verify_msg, seen_urls):
                    st, _ = await runner.join_target(parsed)
                    if st in {"joined", "already_joined"}:
                        joined_channels.append(parsed.display())
                    await asyncio.sleep(2)
                verify_btn = _pick_verify_button(verify_msg.buttons)

        after_msg = verify_msg
        if verify_btn:
            updated = await runner.click_verify(verify_msg, verify_btn, target.value)
            if updated:
                after_msg = updated

        final_groups = []
        for extra in _extract_joinable_urls(after_msg, seen_urls):
            st, _ = await runner.join_target(extra)
            if st in {"joined", "already_joined"}:
                final_groups.append(extra.display())
            await asyncio.sleep(2)

        if final_groups:
            return JoinOutcome(
                target.display(),
                "verified_and_joined",
                f"Channels: {len(joined_channels)}, Groups: {', '.join(final_groups)}",
            )
        if verify_btn or joined_channels:
            return JoinOutcome(
                target.display(),
                "verified_and_joined",
                f"Joined {len(joined_channels)} target(s) & verified",
            )
        return JoinOutcome(target.display(), "failed", "No channel/verify buttons found")
    except Exception as e:
        return JoinOutcome(target.display(), "failed", str(e))


async def check_session_health(session_source: Path | str, session_label: str | None = None) -> tuple[bool, str, str]:
    if isinstance(session_source, Path):
        kind = detect_session_kind(session_source)
        name = session_label or session_source.name
    else:
        kind = detect_string_session_kind(session_source)
        name = session_label or "string_session"

    if kind == "unknown":
        return False, name, "Invalid session format"

    runner = TelethonRunner(session_source) if kind == "telethon" else PyrogramRunner(session_source)
    try:
        label = await runner.start()
        return True, name, f"[{kind}] {label}"
    except Exception as e:
        return False, name, str(e)
    finally:
        await runner.stop()


async def run_session_job(
    session_source: Path | str,
    targets: list[TargetLink],
    on_progress=None,
    session_label: str | None = None,
) -> SessionReport:
    if isinstance(session_source, Path):
        kind = detect_session_kind(session_source)
        name = session_label or session_source.name
    else:
        kind = detect_string_session_kind(session_source)
        name = session_label or "string_session"

    if kind == "unknown":
        return SessionReport(
            session_name=name,
            kind="unknown",
            account_label="Unknown",
            error="Not a valid Telethon or Pyrogram session",
        )

    runner = TelethonRunner(session_source) if kind == "telethon" else PyrogramRunner(session_source)
    report = SessionReport(session_name=name, kind=kind, account_label="")

    try:
        report.account_label = await runner.start()
        for idx, target in enumerate(targets, start=1):
            if on_progress:
                await on_progress(
                    f"`{name}` ({report.account_label}) — [{idx}/{len(targets)}] {target.display()}"
                )

            if target.kind == "bot":
                outcome = await _handle_bot_flow(runner, target)
            else:
                st, detail = await runner.join_target(target)
                outcome = JoinOutcome(target.display(), st, detail)

            report.outcomes.append(outcome)
            if idx < len(targets):
                await _sleep_between_joins()
    except Exception as e:
        report.error = str(e)
    finally:
        await runner.stop()

    return report
