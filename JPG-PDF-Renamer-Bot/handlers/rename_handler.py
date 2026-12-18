"""Rename workflow: receive file → preview name → confirm → send document.

Speed rules: every button branch acknowledges the callback query before any
slow work (especially the upload in ``rename:confirm``), and upload progress
is coalesced through ``UploadProgress``.
"""
from __future__ import annotations

import asyncio
import html
import logging
import os
import uuid
from pathlib import Path

from config import TEMP_DIR, MAX_FILE_SIZE_BYTES, ADMIN_IDS
from services import file_state as state
from keyboards.menus import home_keyboard, rename_cancel_keyboard, rename_confirm_keyboard
from services.file_validation import message_file_info, safe_new_filename
from services.ui import UploadProgress, answer_callback, edit_message_safe, human_size
from services.fast_transfer import download_media_fast

log = logging.getLogger(__name__)


def _stored_source(session: dict | None) -> Path | None:
    if not session or not session.get("source_path"):
        return None
    return Path(session["source_path"])


async def start_rename(client, event, user_id: int, chat_id: int) -> None:
    previous = state.get_rename_session(user_id)
    if previous:
        old_path = _stored_source(previous)
        if old_path:
            old_path.unlink(missing_ok=True)
    state.set_rename_session(user_id, chat_id, "waiting_file")
    await event.edit(
        "<b>✏️ FILE RENAMER</b>\n━━━━━━━━━━━━━━━━━━\n\n"
        "Send one file as a document or media attachment.\n"
        "The bot will ask for the new filename, then show a confirmation preview.\n\n"
        "📌 The original extension is preserved.\n"
        "🔒 Your file is deleted from temporary storage after delivery.\n\n"
        "You can cancel at any time.",
        buttons=rename_cancel_keyboard(),
    )


async def receive_rename_file(client, event, user_id: int, chat_id: int) -> bool:
    """Consume an incoming media message if the user is waiting to choose a file."""
    session = state.get_rename_session(user_id)
    if not session or session["state"] != "waiting_file":
        return False
    info = message_file_info(event.message)
    if not info:
        await client.send_message(chat_id, "I could not detect a downloadable file. Please send it again as an attachment.", buttons=rename_cancel_keyboard())
        return True
    if info["size_bytes"] and info["size_bytes"] > MAX_FILE_SIZE_BYTES:
        await client.send_message(
            chat_id,
            f"⛔ File is {human_size(info['size_bytes'])}; the maximum is {human_size(MAX_FILE_SIZE_BYTES)} (hard cap: 1.9 GB). Send a smaller file.",
            buttons=rename_cancel_keyboard(),
        )
        return True

    extension = Path(info["original_name"]).suffix[:20]
    destination = TEMP_DIR / f"user_{user_id}" / f"rename_{uuid.uuid4().hex}{extension}"
    destination.parent.mkdir(parents=True, exist_ok=True)
    download_progress = None
    if int(info.get("size_bytes") or 0) >= 20 * 1024 * 1024:
        status_message = await client.send_message(
            chat_id,
            "<b>📥 DOWNLOADING FILE TO BOT</b>\n"
            f"📄 <code>{html.escape(info['original_name'][:100])}</code>\n"
            "Telegram is transferring the file to the bot server; live speed and ETA follow below.",
            buttons=rename_cancel_keyboard(),
        )
        download_progress = UploadProgress(
            client, chat_id, status_message.id, "DOWNLOADING FILE TO BOT",
            f"📄 <code>{html.escape(info['original_name'][:100])}</code>", rename_cancel_keyboard(),
        )
        await download_progress.show(0, int(info.get("size_bytes") or 0), immediate=True)
    try:
        if int(info.get("size_bytes") or 0) >= 20 * 1024 * 1024:
            downloaded = await download_media_fast(
                client, event.message, destination, int(info["size_bytes"]), download_progress.feed,
            )
        else:
            downloaded = await client.download_media(event.message, file=str(destination))
        if download_progress:
            await download_progress.close()
        if not downloaded:
            raise RuntimeError("Telegram did not return a downloaded file path.")
        downloaded_path = Path(str(downloaded))
        if downloaded_path != destination and downloaded_path.exists():
            os.replace(downloaded_path, destination)
        if not destination.is_file():
            if downloaded_path.is_file():
                destination = downloaded_path
            else:
                raise FileNotFoundError("Downloaded file was not found on disk.")
        actual_size = destination.stat().st_size
        if download_progress:
            await edit_message_safe(
                client, chat_id, status_message.id,
                "<b>✅ FILE DOWNLOADED TO BOT</b>\n"
                f"📄 <code>{html.escape(info['original_name'][:100])}</code>\n"
                f"📦 Stored on server: <b>{human_size(actual_size)}</b>\n"
                "Next: waiting for the new filename; no conversion is needed for rename.",
                rename_cancel_keyboard(),
            )
        if actual_size > MAX_FILE_SIZE_BYTES:
            destination.unlink(missing_ok=True)
            await client.send_message(
                chat_id,
                f"⛔ File is {human_size(actual_size)}; the maximum is {human_size(MAX_FILE_SIZE_BYTES)} (hard cap: 1.9 GB). Send a smaller file.",
                buttons=rename_cancel_keyboard(),
            )
            return True
        state.set_rename_session(
            user_id, chat_id, "waiting_name", str(destination), info["original_name"],
            actual_size, info["mime_type"], None,
        )
        await client.send_message(
            chat_id,
            "<b>✅ FILE RECEIVED</b>\n━━━━━━━━━━━━━━━━━━\n"
            f"📄 Current name: <code>{html.escape(info['original_name'][:140])}</code>\n"
            f"📦 Size: <b>{human_size(actual_size)}</b>\n\n"
            "Now send the <b>new filename as a text message</b>. Type it with or without the extension — the original extension is preserved.",
            buttons=rename_cancel_keyboard(),
            link_preview=False,
        )
    except Exception as exc:
        log.exception("Could not download file for renaming")
        destination.unlink(missing_ok=True)
        await client.send_message(chat_id, f"❌ Download failed: {html.escape(str(exc)[:250])}", buttons=rename_cancel_keyboard())
    return True


async def receive_new_name(client, event, user_id: int, chat_id: int, raw_name: str) -> bool:
    session = state.get_rename_session(user_id)
    if not session or session["state"] not in {"waiting_name", "confirming"}:
        return False
    try:
        new_name = safe_new_filename(raw_name, session.get("original_name") or "file")
    except ValueError as exc:
        await client.send_message(chat_id, f"⚠️ {html.escape(str(exc))}", buttons=rename_cancel_keyboard())
        return True

    state.set_rename_session(
        user_id, chat_id, "confirming", session.get("source_path"), session.get("original_name"),
        int(session.get("size_bytes") or 0), session.get("mime_type"), new_name,
    )
    await client.send_message(
        chat_id,
        "<b>🔎 CONFIRM FILE NAME</b>\n━━━━━━━━━━━━━━━━━━\n"
        f"📄 Original: <code>{html.escape((session.get('original_name') or 'file')[:140])}</code>\n"
        f"🆕 New name: <code>{html.escape(new_name[:180])}</code>\n"
        f"📦 Size: <b>{human_size(int(session.get('size_bytes') or 0))}</b>\n\n"
        "Confirm to receive the renamed file as a document.",
        buttons=rename_confirm_keyboard(),
        link_preview=False,
    )
    return True


async def handle_rename_callback(client, event, action: str, user_id: int, chat_id: int, user_locks) -> bool:
    if not action.startswith("rename:"):
        return False
    operation = action.split(":", 1)[1]

    if operation == "start":
        await answer_callback(event)
        await start_rename(client, event, user_id, chat_id)
        return True

    if operation == "cancel":
        await answer_callback(event, "🗑️ Cancelling…")
        async with user_locks.setdefault(user_id, asyncio.Lock()):
            await cancel_rename(client, user_id, chat_id, notify=False)
        await event.edit("✅ Rename process cancelled. Temporary file removed.", buttons=home_keyboard(user_id in ADMIN_IDS))
        return True

    if operation == "edit":
        await answer_callback(event)
        async with user_locks.setdefault(user_id, asyncio.Lock()):
            session = state.get_rename_session(user_id)
            if not session or not session.get("source_path"):
                await event.edit("No file is waiting to be renamed. Start again.", buttons=home_keyboard(user_id in ADMIN_IDS))
                return True
            state.set_rename_session(
                user_id, chat_id, "waiting_name", session.get("source_path"), session.get("original_name"),
                int(session.get("size_bytes") or 0), session.get("mime_type"), None,
            )
            await event.edit(
                "✏️ Send the new filename as a text message.\n"
                f"Original extension: <code>{html.escape(Path(session.get('original_name') or '').suffix or '(none)')}</code>",
                buttons=rename_cancel_keyboard(),
            )
        return True

    if operation == "confirm":
        session = state.get_rename_session(user_id)
        if not session or session["state"] != "confirming" or not session.get("source_path") or not session.get("proposed_name"):
            await answer_callback(event, "This rename preview expired.", alert=True)
            await event.edit("This rename preview expired. Please start again.", buttons=home_keyboard(user_id in ADMIN_IDS))
            return True
        # Acknowledge BEFORE the upload so the button spinner dies instantly.
        await answer_callback(event, "📤 Sending renamed file…")
        async with user_locks.setdefault(user_id, asyncio.Lock()):
            return await _confirm_and_send(client, event, user_id, chat_id)

    await answer_callback(event)
    return True


async def _confirm_and_send(client, event, user_id: int, chat_id: int) -> bool:
    session = state.get_rename_session(user_id)
    if not session or session["state"] != "confirming" or not session.get("source_path") or not session.get("proposed_name"):
        await event.edit("This rename preview expired. Please start again.", buttons=home_keyboard(user_id in ADMIN_IDS))
        return True
    source = Path(session["source_path"])
    if not source.is_file():
        state.delete_rename_session(user_id)
        await event.edit("❌ The temporary source file is missing. Please send it again.", buttons=home_keyboard(user_id in ADMIN_IDS))
        return True
    target = source.parent / session["proposed_name"]
    if target.resolve() != source.resolve() and target.exists():
        stem, suffix = target.stem, target.suffix
        number = 2
        while target.exists():
            target = source.parent / f"{stem}_{number}{suffix}"
            number += 1
    try:
        os.replace(source, target)
        progress = UploadProgress(
            client, chat_id, int(event.message_id),
            "SENDING RENAMED FILE",
            f"📄 <code>{html.escape(target.name[:140])}</code>",
            rename_cancel_keyboard(),
        )
        await progress.show(0, target.stat().st_size, immediate=True)

        await client.send_file(
            chat_id,
            str(target),
            caption=(
                "✅ <b>FILE RENAMED SUCCESSFULLY</b>\n"
                f"📄 <code>{html.escape(target.name[:180])}</code>\n"
                f"📦 Size: <b>{human_size(target.stat().st_size)}</b>"
            ),
            force_document=True,
            part_size_kb=512,
            progress_callback=progress.feed,
        )
        await progress.close()
    except Exception as exc:
        log.exception("Rename upload failed")
        # Keep the file/session for a retry, and point the session at its new target path.
        if target.exists():
            state.set_rename_session(
                user_id, chat_id, "confirming", str(target), session.get("original_name"),
                int(session.get("size_bytes") or 0), session.get("mime_type"), target.name,
            )
        await event.edit(
            f"❌ Could not send the renamed file: {html.escape(str(exc)[:300])}\nYou can retry the confirmation.",
            buttons=rename_confirm_keyboard(),
        )
        return True

    state.record_rename(user_id, session.get("original_name") or "file", target.name, int(session.get("size_bytes") or 0))
    target.unlink(missing_ok=True)
    state.delete_rename_session(user_id)
    try:
        await event.edit("✅ Your renamed file has been sent above. The temporary copy was removed.", buttons=home_keyboard(user_id in ADMIN_IDS))
    except Exception:
        log.debug("Rename succeeded but its confirmation message could not be updated", exc_info=True)
    return True


async def cancel_rename(client, user_id: int, chat_id: int, notify: bool = True) -> bool:
    session = state.get_rename_session(user_id)
    if not session:
        return False
    source = _stored_source(session)
    if source:
        source.unlink(missing_ok=True)
    state.delete_rename_session(user_id)
    if notify:
        await client.send_message(chat_id, "✅ Rename process cancelled. Temporary file removed.")
    return True
