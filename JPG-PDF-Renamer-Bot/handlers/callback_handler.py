"""Central inline-button callback dispatcher.

Speed rules for this module (the bot must always feel instant):

- ``event.answer()`` is awaited before any network-heavy work so Telegram's
  loading spinner never sticks.
- ``event.get_sender()`` is not on the critical path; user tracking runs as a
  fire-and-forget task.
"""
from __future__ import annotations

import asyncio
import logging

from config import ADMIN_IDS
from services import file_state as state
from handlers.pdf_handler import handle_pdf_callback
from handlers.rename_handler import handle_rename_callback
from handlers.merge_handler import handle_merge_callback
from keyboards.menus import home_keyboard, admin_keyboard
from services.ui import show_home, help_text, answer_callback
from services.cleanup import cleanup_old_data

log = logging.getLogger(__name__)


async def _track_user(event, user_id: int) -> None:
    """Record the user in the background; never blocks a button press."""
    try:
        sender = await event.get_sender()
        if sender:
            state.upsert_user(user_id, getattr(sender, "username", None), getattr(sender, "first_name", None))
        else:
            state.upsert_user(user_id, None, None)
    except Exception:
        log.debug("User tracking failed", exc_info=True)


async def handle_callback(client, event, user_locks, job_tasks) -> None:
    user_id = int(event.sender_id or 0)
    chat_id = int(event.chat_id or 0)
    data = (event.data or b"").decode("utf-8", errors="ignore")
    if not data:
        await answer_callback(event)
        return

    # Off the critical path: tracking must never delay the ack below.
    asyncio.create_task(_track_user(event, user_id))

    try:
        if data.startswith("pdf:"):
            await handle_pdf_callback(client, event, data, user_id, chat_id, user_locks, job_tasks)
        elif data.startswith("merge:"):
            await handle_merge_callback(client, event, data, user_id, chat_id, user_locks, job_tasks)
        elif data.startswith("rename:"):
            await handle_rename_callback(client, event, data, user_id, chat_id, user_locks)
        elif data == "menu:home":
            await answer_callback(event)
            sender = await event.get_sender()
            await show_home(client, chat_id, user_id, getattr(sender, "first_name", None), event.message_id, ADMIN_IDS)
        elif data == "help":
            await answer_callback(event)
            await client.edit_message(chat_id, event.message_id, help_text(), buttons=home_keyboard(user_id in ADMIN_IDS), link_preview=False)
        elif data == "usage":
            await answer_callback(event)
            usage = state.user_usage(user_id)
            await client.edit_message(
                chat_id,
                event.message_id,
                "<b>📊 YOUR USAGE</b>\n━━━━━━━━━━━━━━━━━━\n"
                f"📄 PDFs created: <b>{usage['completed_pdfs']:,}</b>\n"
                f"🖼️ Photos processed: <b>{usage['photos_processed']:,}</b>\n"
                f"🔀 PDFs merged: <b>{usage['merges_completed']:,}</b>\n"
                f"📑 Pages merged: <b>{usage['merged_pages']:,}</b>\n"
                f"✏️ Files renamed: <b>{usage['files_renamed']:,}</b>",
                buttons=home_keyboard(user_id in ADMIN_IDS),
            )
        elif data in {"admin", "admin:cleanup"}:
            if user_id not in ADMIN_IDS:
                await answer_callback(event, "Admin only.", alert=True)
            elif data == "admin:cleanup":
                await answer_callback(event, "🧹 Cleaning up…")
                result = cleanup_old_data()
                await client.edit_message(
                    chat_id,
                    event.message_id,
                    "🧹 <b>Cleanup completed</b>\n"
                    f"Old jobs removed: <b>{result['jobs_removed']}</b>\n"
                    f"Expired rename files removed: <b>{result['rename_files_removed']}</b>\n"
                    f"Expired merges removed: <b>{result.get('merges_removed', 0)}</b>",
                    buttons=admin_keyboard(),
                )
            else:
                await answer_callback(event)
                stats = state.overall_stats()
                await client.edit_message(
                    chat_id,
                    event.message_id,
                    "<b>🛡️ ADMIN PANEL</b>\n━━━━━━━━━━━━━━━━━━\n"
                    f"👤 Users: <b>{stats['users']:,}</b>\n"
                    f"📄 Completed PDFs: <b>{stats['pdfs']:,}</b>\n"
                    f"🖼️ Photos processed: <b>{stats['photos']:,}</b>\n"
                    f"🔀 PDFs merged: <b>{stats['merges']:,}</b>\n"
                    f"📑 Pages merged: <b>{stats['merged_pages']:,}</b>\n"
                    f"✏️ Files renamed: <b>{stats['renamed']:,}</b>\n"
                    f"📥 Collecting jobs: <b>{stats['active_jobs']:,}</b>",
                    buttons=admin_keyboard(),
                )
        else:
            await answer_callback(event)
            return
    except Exception as exc:
        log.exception("Callback processing failed (%s)", data)
        await answer_callback(event, f"Something went wrong: {str(exc)[:120]}", alert=True)
