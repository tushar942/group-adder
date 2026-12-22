import asyncio
import logging
import shutil
import time
import uuid
import zipfile
from pathlib import Path

from telethon import Button, TelegramClient, events

from config import ADMIN_IDS, API_HASH, API_ID, BOT_TOKEN, TEMP_DIR, validate_config
from joiner import SessionReport, check_session_health, run_session_job
from session_detector import extract_string_sessions
from storage import add_groups, clear_groups, extract_links_from_text, load_groups, save_groups

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("bot")

JOB_LOCK = asyncio.Lock()
PENDING_JOBS = {}


def _is_allowed(user_id):
    return not ADMIN_IDS or (user_id is not None and user_id in ADMIN_IDS)


def _extract_sessions_from_zip(zip_path: Path, dest_dir: Path) -> list[Path]:
    sessions = []
    dest_root = dest_dir.resolve()

    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            fname = Path(info.filename).name
            if not fname.lower().endswith(".session"):
                continue

            out_path = (dest_dir / fname).resolve()
            if not str(out_path).startswith(str(dest_root)):
                continue
            if out_path.exists():
                out_path = dest_dir / f"{uuid.uuid4().hex[:6]}_{fname}"

            with zf.open(info, "r") as src, open(out_path, "wb") as dst:
                shutil.copyfileobj(src, dst)
            sessions.append(out_path)

    return sorted(sessions, key=lambda p: p.name.lower())


STATUS_LABELS = {
    "joined": "Joined",
    "already_joined": "Already joined",
    "verified_and_joined": "Verified and joined",
    "floodwait": "FloodWait",
    "failed": "Failed",
}


def _status_label(status: str) -> str:
    return STATUS_LABELS.get(status, status.replace("_", " ").capitalize())


def _build_summary(reports: list[SessionReport], target_count: int) -> str:
    lines = [f"**Auto-join done** ({len(reports)} session(s), {target_count} target(s))\n"]
    for rep in reports:
        head = f"• `{rep.session_name}` [{rep.kind}] ({rep.account_label or 'unknown'})"
        if rep.error:
            lines.append(f"{head} — Error: {rep.error}")
            continue

        joined = sum(1 for o in rep.outcomes if o.status in {"joined", "verified_and_joined"})
        already = sum(1 for o in rep.outcomes if o.status == "already_joined")
        flood = sum(1 for o in rep.outcomes if o.status == "floodwait")
        failed = sum(1 for o in rep.outcomes if o.status == "failed")

        lines.append(f"{head}\n  Joined: {joined} | Already: {already} | FloodWait: {flood} | Failed: {failed}")
        for o in rep.outcomes:
            if o.status in {"failed", "floodwait"}:
                lines.append(f"    - {o.target}: [{_status_label(o.status)}] {o.detail}")

    return "\n".join(lines)


def _build_full_report(reports: list[SessionReport]) -> str:
    lines = []
    for rep in reports:
        lines.append(f"=== {rep.session_name} [{rep.kind}] ({rep.account_label}) ===")
        if rep.error:
            lines.append(f"Error: {rep.error}")
        for o in rep.outcomes:
            lines.append(f"  [{_status_label(o.status)}] {o.target} -> {o.detail}")
        lines.append("")
    return "\n".join(lines)


async def _run_session_batch(event, session_items: list[tuple[str, Path | str]], targets, job_dir: Path, status_msg):
    last_edit = 0.0

    async def on_progress(msg_text: str):
        nonlocal last_edit
        now = time.monotonic()
        if now - last_edit < 3.0:
            return
        last_edit = now
        try:
            await status_msg.edit(f"**Running...**\n{msg_text}", link_preview=False)
        except Exception:
            pass

    reports = []
    for label, source in session_items:
        reports.append(
            await run_session_job(source, targets, on_progress=on_progress, session_label=label)
        )

    summary = _build_summary(reports, len(targets))
    if len(summary) > 3900:
        summary = summary[:3900] + "\n..."
    await status_msg.edit(summary, link_preview=False)

    report_path = job_dir / "Joinreport.txt"
    report_path.write_text(_build_full_report(reports), encoding="utf-8")
    await event.reply(file=str(report_path), message="Detailed report attached.")


async def _stage_sessions_document(event, doc_event, force_sessions: bool = False):
    fname = (doc_event.file.name or "").lower()
    if not (fname.endswith(".zip") or fname.endswith(".txt")):
        await event.reply("Sirf `.zip` (`.session` files) ya `.txt` (string sessions) bhejein.")
        return

    targets = load_groups()
    if not targets:
        await event.reply("Pehle `/setgroups` ya groups `.txt` file se links save karein.")
        return

    job_dir = TEMP_DIR / f"job_{uuid.uuid4().hex[:8]}"
    job_dir.mkdir(parents=True, exist_ok=True)
    status_msg = await event.reply("Sessions load ho rahe hain...")

    try:
        if fname.endswith(".zip"):
            zip_path = job_dir / "sessions.zip"
            await doc_event.download_media(file=str(zip_path))
            sessions = _extract_sessions_from_zip(zip_path, job_dir)
            if not sessions:
                shutil.rmtree(job_dir, ignore_errors=True)
                await status_msg.edit("`.zip` ke andar koi `.session` file nahi mili.")
                return
            items = [(s.name, s) for s in sessions]
        else:
            raw_bytes = await doc_event.download_media(bytes)
            text = raw_bytes.decode("utf-8", errors="ignore")
            string_sessions = extract_string_sessions(text)
            if not string_sessions:
                shutil.rmtree(job_dir, ignore_errors=True)
                msg = (
                    "Is `.txt` file mein koi valid string session nahi mila."
                    if force_sessions
                    else "Is `.txt` file mein koi valid link ya string session nahi mila."
                )
                await status_msg.edit(msg)
                return
            items = [(label, s) for label, s in string_sessions]

        valid_items = []
        status_lines = []
        for label, src in items:
            ok, name, info = await check_session_health(src, label)
            if ok:
                valid_items.append((label, src))
                status_lines.append(f"• `{name}` — valid ({info})")
            else:
                status_lines.append(f"• `{name}` — invalid ({info})")

        if not valid_items:
            shutil.rmtree(job_dir, ignore_errors=True)
            await status_msg.edit("Koi bhi valid session nahi mila:\n" + "\n".join(status_lines[:15]))
            return

        old = PENDING_JOBS.pop(event.chat_id, None)
        if old:
            shutil.rmtree(old["job_dir"], ignore_errors=True)

        PENDING_JOBS[event.chat_id] = {
            "job_dir": job_dir,
            "items": valid_items,
            "targets": targets,
        }

        preview = "\n".join(status_lines[:15])
        if len(status_lines) > 15:
            preview += f"\n... +{len(status_lines) - 15} more"

        await status_msg.edit(
            f"**Ready to join**\n"
            f"• Valid sessions: `{len(valid_items)}/{len(items)}`\n"
            f"• Targets: `{len(targets)}`\n\n"
            f"{preview}\n\n"
            f"Neeche button dabakar start karein:",
            buttons=[[Button.inline("Start join", b"start_join"), Button.inline("Cancel", b"cancel_join")]],
        )
    except zipfile.BadZipFile:
        shutil.rmtree(job_dir, ignore_errors=True)
        await status_msg.edit("Invalid `.zip` file.")
    except Exception as e:
        shutil.rmtree(job_dir, ignore_errors=True)
        log.exception("Failed to stage sessions")
        await status_msg.edit(f"Error: {e}")


def setup_handlers(bot: TelegramClient):
    @bot.on(events.NewMessage(pattern=r"^/(start|help)(?:\s|$)"))
    async def on_start(event):
        if not _is_allowed(event.sender_id):
            return
        await event.reply(
            "**Auto group-joiner bot**\n\n"
            "`/setgroups <links>` — Target groups/bots save karein (ya `.txt` file ke saath bhejein)\n"
            "`/addgroups <links>` — Existing list mein links add karein\n"
            "`/listgroups` — Saved targets dekhein\n"
            "`/cleargroups` — Saved list clear karein\n"
            "`/sessions` — Sessions `.txt` ya `.zip` run karein (direct upload bhi auto-detect hota hai)"
        )

    @bot.on(events.NewMessage(pattern=r"^/listgroups(?:\s|$)"))
    async def on_list(event):
        if not _is_allowed(event.sender_id):
            return
        targets = load_groups()
        if not targets:
            await event.reply("Koi target save nahi hai. `/setgroups <links>` use karein.")
            return
        lines = [f"**Saved targets ({len(targets)}):**"] + [
            f"{i}. [{t.kind}] {t.display()}" for i, t in enumerate(targets, 1)
        ]
        msg = "\n".join(lines)
        if len(msg) > 4000:
            msg = msg[:3950] + "\n... (truncated)"
        await event.reply(msg, link_preview=False)

    @bot.on(events.NewMessage(pattern=r"^/cleargroups(?:\s|$)"))
    async def on_clear(event):
        if not _is_allowed(event.sender_id):
            return
        clear_groups()
        await event.reply("Saved targets clear ho gaye.")

    @bot.on(events.NewMessage(pattern=r"^/(setgroups|addgroups)(?:@[A-Za-z0-9_]+)?(?:\s+([\s\S]*))?$"))
    async def on_set_add(event):
        if not _is_allowed(event.sender_id) or event.document is not None:
            return
        cmd = event.pattern_match.group(1)
        raw = event.pattern_match.group(2) or ""

        if not raw and event.is_reply:
            replied = await event.get_reply_message()
            if replied and replied.raw_text:
                raw = replied.raw_text

        targets = extract_links_from_text(raw)
        if not targets:
            await event.reply(
                f"Valid links nahi mile.\nExample: `/{cmd} https://t.me/group1 https://t.me/+hash https://t.me/verifybot`"
            )
            return

        if cmd == "setgroups":
            save_groups(targets)
            await event.reply(f"{len(targets)} link(s) save ho gaye.")
        else:
            all_t, added = add_groups(targets)
            await event.reply(f"{added} naye link(s) add hue. Total: {len(all_t)}.")

    @bot.on(events.NewMessage(pattern=r"^/sessions(?:\s+([\s\S]*))?$"))
    async def on_sessions_cmd(event):
        if not _is_allowed(event.sender_id) or event.document is not None:
            return

        if event.is_reply:
            replied = await event.get_reply_message()
            if replied and replied.document is not None:
                await _stage_sessions_document(event, replied, force_sessions=True)
                return
            raw = (replied.raw_text or "") if replied else ""
        else:
            raw = event.pattern_match.group(1) or ""

        string_sessions = extract_string_sessions(raw)
        if not string_sessions:
            await event.reply(
                "Sessions `.txt` ya `.zip` file bhejein (ya `/sessions` ke saath reply/paste karein)."
            )
            return

        targets = load_groups()
        if not targets:
            await event.reply("Pehle `/setgroups` ya groups `.txt` file se links save karein.")
            return

        job_dir = TEMP_DIR / f"job_{uuid.uuid4().hex[:8]}"
        job_dir.mkdir(parents=True, exist_ok=True)
        items = [(label, s) for label, s in string_sessions]

        old = PENDING_JOBS.pop(event.chat_id, None)
        if old:
            shutil.rmtree(old["job_dir"], ignore_errors=True)

        PENDING_JOBS[event.chat_id] = {
            "job_dir": job_dir,
            "items": items,
            "targets": targets,
        }

        await event.reply(
            f"**Ready to join**\n"
            f"• Sessions: `{len(items)}`\n"
            f"• Targets: `{len(targets)}`\n\n"
            f"Neeche button dabakar start karein:",
            buttons=[[Button.inline("Start join", b"start_join"), Button.inline("Cancel", b"cancel_join")]],
        )

    @bot.on(events.CallbackQuery(data=b"start_join"))
    async def on_start_join_cb(event):
        if not _is_allowed(event.sender_id):
            await event.answer("Unauthorized", alert=True)
            return
        if JOB_LOCK.locked():
            await event.answer("Ek job abhi chal raha hai, wait karein.", alert=True)
            return

        job = PENDING_JOBS.pop(event.chat_id, None)
        if not job:
            await event.answer("Koi pending sessions nahi mile.", alert=True)
            return

        await event.answer("Joining start ho rahi hai...")
        status_msg = await event.get_message()
        await status_msg.edit(
            f"{len(job['items'])} session(s) aur {len(job['targets'])} target(s) par joining start..."
        )

        async with JOB_LOCK:
            try:
                await _run_session_batch(
                    status_msg,
                    job["items"],
                    job["targets"],
                    job["job_dir"],
                    status_msg,
                )
            except Exception as e:
                log.exception("Job failed")
                await status_msg.edit(f"Error: {e}")
            finally:
                shutil.rmtree(job["job_dir"], ignore_errors=True)

    @bot.on(events.CallbackQuery(data=b"cancel_join"))
    async def on_cancel_join_cb(event):
        if not _is_allowed(event.sender_id):
            await event.answer("Unauthorized", alert=True)
            return
        job = PENDING_JOBS.pop(event.chat_id, None)
        if job:
            shutil.rmtree(job["job_dir"], ignore_errors=True)
        await event.answer("Cancelled")
        await event.edit("Job cancel kar diya gaya.")

    @bot.on(events.NewMessage(func=lambda e: e.document is not None))
    async def on_file(event):
        if not _is_allowed(event.sender_id):
            return

        fname = (event.file.name or "").lower()
        caption = (event.raw_text or "").lower()

        if fname.endswith(".zip"):
            await _stage_sessions_document(event, event, force_sessions=True)
            return

        if not fname.endswith(".txt"):
            return

        if caption.startswith("/sessions"):
            await _stage_sessions_document(event, event, force_sessions=True)
            return

        data = await event.download_media(bytes)
        text = data.decode("utf-8", errors="ignore")

        if not caption.startswith(("/setgroups", "/addgroups")):
            string_sessions = extract_string_sessions(text)
            if string_sessions:
                await _stage_sessions_document(event, event, force_sessions=True)
                return

        targets = extract_links_from_text(text)
        if not targets:
            await event.reply("Is `.txt` file mein koi valid Telegram link ya string session nahi mila.")
            return
        if caption.startswith("/addgroups") or ("add" in caption and not caption.startswith("/setgroups")):
            all_t, added = add_groups(targets)
            await event.reply(f"{added} naye link(s) add hue. Total: {len(all_t)}.")
        else:
            save_groups(targets)
            await event.reply(f"{len(targets)} link(s) `.txt` se save ho gaye.")


def main():
    errors = validate_config()
    if errors:
        for err in errors:
            log.error(err)
        raise SystemExit(1)

    bot = TelegramClient("bot_controller", API_ID, API_HASH).start(bot_token=BOT_TOKEN)
    setup_handlers(bot)
    log.info("Bot started")
    bot.run_until_disconnected()


if __name__ == "__main__":
    main()
