"""Central inline-button callback dispatcher."""
from __future__ import annotations

import logging

from telethon import Button

from config import ADMIN_IDS
from services import file_state as state
from handlers.pdf_handler import handle_pdf_callback
from handlers.rename_handler import handle_rename_callback
from handlers.merge_handler import handle_merge_callback
from keyboards.menus import home_keyboard, admin_keyboard
from services.ui import show_home, help_text, edit_message_safe
from services.cleanup import cleanup_old_data

log = logging.getLogger(__name__)


async def handle_callback(client, event, user_locks, job_tasks) -> None:
    user_id = int(event.sender_id or 0)
    chat_id = int(event.chat_id or 0)
    data = (event.data or b"").decode("utf-8", errors="ignore")
    if not data:
        try:
            await event.answer()
        except Exception:
            pass
        return

    try:
        sender = await event.get_sender()
        if sender:
            state.upsert_user(user_id, getattr(sender, "username", None), getattr(sender, "first_name", None))

        if data.startswith("pdf:"):
            await handle_pdf_callback(client, event, data, user_id, chat_id, user_locks, job_tasks)
        elif data.startswith("merge:"):
            await handle_merge_callback(client, event, data, user_id, chat_id, user_locks, job_tasks)
        elif data.startswith("rename:"):
            import asyncio
            async with user_locks.setdefault(user_id, asyncio.Lock()):
                await handle_rename_callback(client, event, data, user_id, chat_id)
        elif data == "menu:home":
            sender = await event.get_sender()
            await show_home(client, chat_id, user_id, getattr(sender, "first_name", None), event.message_id, ADMIN_IDS)
        elif data == "help":
            await event.edit(help_text(), buttons=home_keyboard(user_id in ADMIN_IDS), link_preview=False)
        elif data == "usage":
            usage = state.user_usage(user_id)
            await event.edit(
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
                await event.answer("Admin only.", alert=True)
            elif data == "admin:cleanup":
                result = cleanup_old_data()
                await event.edit(
                    "🧹 <b>Cleanup completed</b>\n"
                    f"Old jobs removed: <b>{result['jobs_removed']}</b>\n"
                    f"Expired rename files removed: <b>{result['rename_files_removed']}</b>\n"
                    f"Expired merges removed: <b>{result.get('merges_removed', 0)}</b>",
                    buttons=admin_keyboard(),
                )
            else:
                stats = state.overall_stats()
                await event.edit(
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
            await event.answer()
            return
    except Exception as exc:
        log.exception("Callback processing failed (%s)", data)
        try:
            await event.answer(f"Something went wrong: {str(exc)[:120]}", alert=True)
        except Exception:
            pass
        return

    # Stop the Telegram loading spinner. Some error branches above may already have answered.
    try:
        await event.answer()
    except Exception:
        pass
