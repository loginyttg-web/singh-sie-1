"""Text command handlers."""
from __future__ import annotations

import asyncio
import logging

from config import ADMIN_IDS
from services import file_state as state
from keyboards.menus import home_keyboard, admin_keyboard
from services.ui import home_text, help_text, show_home, edit_message_safe, human_size

log = logging.getLogger(__name__)


async def handle_command(client, event, locks, tasks) -> bool:
    """Handle standard commands; return True when the message was a command."""
    text = (event.raw_text or "").strip()
    if not text.startswith("/"):
        return False
    command = text.split(maxsplit=1)[0].split("@", 1)[0].lower()
    sender = await event.get_sender()
    user_id = int(event.sender_id)
    chat_id = int(event.chat_id)
    first_name = getattr(sender, "first_name", None)
    state.upsert_user(user_id, getattr(sender, "username", None), first_name)

    if command == "/start":
        await show_home(client, chat_id, user_id, first_name, admin_ids=ADMIN_IDS)
    elif command in {"/help", "/starthelp"}:
        await client.send_message(chat_id, help_text(), buttons=home_keyboard(user_id in ADMIN_IDS), link_preview=False)
    elif command in {"/myusage", "/usage"}:
        usage = state.user_usage(user_id)
        await client.send_message(
            chat_id,
            "<b>📊 YOUR USAGE</b>\n━━━━━━━━━━━━━━━━━━\n"
            f"📄 PDFs created: <b>{usage['completed_pdfs']:,}</b>\n"
            f"🖼️ Photos processed: <b>{usage['photos_processed']:,}</b>\n"
            f"🔀 PDFs merged: <b>{usage['merges_completed']:,}</b>\n"
            f"📑 Pages merged: <b>{usage['merged_pages']:,}</b>\n"
            f"✏️ Files renamed: <b>{usage['files_renamed']:,}</b>",
            buttons=home_keyboard(user_id in ADMIN_IDS), link_preview=False,
        )
    elif command == "/cancel":
        from handlers.rename_handler import cancel_rename
        from handlers.pdf_handler import cancel_collecting_job
        from handlers.merge_handler import cancel_merge
        async with locks.setdefault(user_id, asyncio.Lock()):
            cancelled_rename = await cancel_rename(client, user_id, chat_id, notify=False)
            cancelled_pdf = False if cancelled_rename else await cancel_collecting_job(client, user_id, chat_id, notify=False)
            cancelled_merge = False if (cancelled_rename or cancelled_pdf) else await cancel_merge(client, user_id, chat_id, notify=False)
        if cancelled_rename:
            await client.send_message(chat_id, "✅ Rename process cancelled.", buttons=home_keyboard(user_id in ADMIN_IDS))
        elif cancelled_pdf:
            await client.send_message(chat_id, "✅ PDF collection cancelled.", buttons=home_keyboard(user_id in ADMIN_IDS))
        elif cancelled_merge:
            await client.send_message(chat_id, "✅ Merge cancelled. Temporary PDFs removed.", buttons=home_keyboard(user_id in ADMIN_IDS))
        else:
            job = state.get_active_job(user_id)
            if job and job["status"] == "processing":
                msg = "⏳ PDF is already processing. Please wait for it to finish."
            else:
                msg = "There is no rename prompt, collecting PDF job, or active merge to cancel."
            await client.send_message(chat_id, msg, buttons=home_keyboard(user_id in ADMIN_IDS))
    elif command in {"/admin", "/stats"}:
        if user_id not in ADMIN_IDS:
            await event.reply("⛔ This command is for the bot admin only.")
        else:
            from services.file_state import overall_stats
            stats = overall_stats()
            await client.send_message(
                chat_id,
                "<b>🛡️ ADMIN PANEL</b>\n━━━━━━━━━━━━━━━━━━\n"
                f"👤 Users: <b>{stats['users']:,}</b>\n"
                f"📄 Completed PDFs: <b>{stats['pdfs']:,}</b>\n"
                f"🖼️ Photos processed: <b>{stats['photos']:,}</b>\n"
                f"🔀 PDFs merged: <b>{stats['merges']:,}</b>\n"
                f"📑 Pages merged: <b>{stats['merged_pages']:,}</b>\n"
                f"✏️ Files renamed: <b>{stats['renamed']:,}</b>\n"
                f"📥 Collecting PDF jobs: <b>{stats['active_jobs']:,}</b>",
                buttons=admin_keyboard(), link_preview=False,
            )
    elif command == "/cleanup":
        if user_id not in ADMIN_IDS:
            await event.reply("⛔ This command is for the bot admin only.")
        else:
            from services.cleanup import cleanup_old_data
            result = cleanup_old_data()
            await client.send_message(
                chat_id,
                "🧹 <b>Cleanup completed</b>\n"
                f"Old jobs removed: <b>{result['jobs_removed']}</b>\n"
                f"Expired rename files removed: <b>{result['rename_files_removed']}</b>\n"
                f"Expired merges removed: <b>{result.get('merges_removed', 0)}</b>",
                buttons=admin_keyboard(), link_preview=False,
            )
    else:
        return False
    return True
