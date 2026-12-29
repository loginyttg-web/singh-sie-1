"""Entry point for the JPG → PDF + File Renamer Telegram bot."""
from __future__ import annotations

import asyncio
import logging

from telethon import TelegramClient, events
from telethon.sessions import StringSession

from config import API_ID, API_HASH, BOT_TOKEN, LOG_LEVEL, ensure_directories
from services import file_state as state
from handlers.start import handle_command
from handlers.media_handler import handle_incoming_media
from handlers.rename_handler import receive_new_name
from handlers.pdf_handler import receive_pdf_name
from handlers.merge_handler import receive_merge_name
from handlers.callback_handler import handle_callback

logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
log = logging.getLogger("file-tools-bot")

ensure_directories()
# In-memory session: no SQLite session file. The bot logs in with BOT_TOKEN on each start.
client = TelegramClient(StringSession(), API_ID, API_HASH, flood_sleep_threshold=60)
user_locks: dict[int, asyncio.Lock] = {}
job_tasks: dict[int, asyncio.Task] = {}


async def incoming_message(event) -> None:
    if not event.is_private or not event.sender_id:
        return

    user_id = int(event.sender_id)
    chat_id = int(event.chat_id)
    text = (event.raw_text or "").strip()
    has_media = bool(getattr(event.message, "media", None)) and not bool(getattr(event.message, "web_preview", None))

    try:
        # Slash commands take priority only when the message itself has no attachment.
        if text.startswith("/") and not has_media:
            handled = await handle_command(client, event, user_locks, job_tasks)
            if handled:
                return
            # Unknown command should not accidentally become a requested filename.
            await client.send_message(chat_id, "Unknown command. Use /start to open the menu or /help for instructions.")
            return

        if has_media:
            consumed = await handle_incoming_media(client, event, user_id, chat_id, user_locks)
            if consumed:
                return
            # Non-image media is a suitable source for the renamer, but only after the user starts that flow.
            await client.send_message(
                chat_id,
                "📎 File received, but no tool is waiting for it. Tap <b>JPG → PDF</b> for images, <b>Merge PDFs</b> for PDFs, or <b>Rename File</b> to rename a file.",
            )
            return

        # Typed output names for PDF jobs / merges come before the rename flow.
        if text:
            naming_job = state.get_active_job(user_id)
            if naming_job and naming_job["status"] == "naming":
                await receive_pdf_name(client, event, user_id, chat_id, text, user_locks, job_tasks)
                return
            naming_merge = state.get_merge_session(user_id)
            if naming_merge and naming_merge["state"] == "naming":
                await receive_merge_name(client, event, user_id, chat_id, text, user_locks, job_tasks)
                return

        session = state.get_rename_session(user_id)
        if session and session["state"] in {"waiting_name", "confirming"} and text:
            async with user_locks.setdefault(user_id, asyncio.Lock()):
                await receive_new_name(client, event, user_id, chat_id, text)
            return
        if session and session["state"] == "waiting_file" and text:
            await client.send_message(chat_id, "✏️ Please send the file attachment you want to rename, or cancel the process.")
            return
    except Exception:
        log.exception("Incoming message handler failed for user %s", user_id)
        try:
            await client.send_message(chat_id, "❌ Something went wrong while processing that message. Use /start to reopen the menu.")
        except Exception:
            pass


async def callback_query(event) -> None:
    if not event.sender_id:
        return
    await handle_callback(client, event, user_locks, job_tasks)


async def main() -> None:
    ensure_directories()
    state.initialize()

    # A deployment can restart while a job was processing. Keep its input files and allow retry.
    recovered = state.recover_processing_jobs_on_startup()
    if recovered:
        log.warning("Recovered %s jobs interrupted during the previous run", recovered)
    interrupted = state.mark_orphaned_jobs_interrupted()
    if interrupted:
        log.warning("Marked %s jobs interrupted because their working files were missing", len(interrupted))
    recovered_merges = state.recover_merge_sessions_on_startup()
    if recovered_merges:
        log.warning("Recovered %s merge sessions interrupted during the previous run", recovered_merges)

    client.parse_mode = "html"
    client.add_event_handler(incoming_message, events.NewMessage(incoming=True))
    client.add_event_handler(callback_query, events.CallbackQuery())
    await client.start(bot_token=BOT_TOKEN)
    me = await client.get_me()
    log.info("Bot started as @%s (id=%s)", getattr(me, "username", "unknown"), getattr(me, "id", "unknown"))
    log.info("Ready to receive messages.")
    await client.run_until_disconnected()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        log.info("Bot shutdown requested.")
