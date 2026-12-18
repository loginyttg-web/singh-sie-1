"""Route incoming Telegram media into PDF collection or file renaming."""
from __future__ import annotations

import asyncio
import html
import logging
import os
import uuid
from telethon import Button
from pathlib import Path

from config import JOBS_DIR, MAX_FILE_SIZE_BYTES, MAX_IMAGES_PER_PDF, ADMIN_IDS
from services import file_state as state
from services.inflight import downloading
from keyboards.menus import home_keyboard, pdf_job_keyboard, merge_keyboard
from services.file_validation import message_file_info, is_supported_image, is_pdf_file, validate_image_file
from services.ui import UploadProgress, human_size, pdf_dashboard_text, debounced_edit
from services.fast_transfer import download_media_fast
from handlers.rename_handler import receive_rename_file
from handlers.merge_handler import receive_merge_pdf

log = logging.getLogger(__name__)

# Download several photos of one batch at once instead of one after another.
_DOWNLOAD_SLOTS = asyncio.Semaphore(6)


async def handle_incoming_media(client, event, user_id: int, chat_id: int, user_locks) -> bool:
    """Handle media messages. Returns True when the message was consumed."""
    session = state.get_rename_session(user_id)
    info = message_file_info(event.message)

    if session and session["state"] == "waiting_file":
        async with user_locks.setdefault(user_id, asyncio.Lock()):
            # Re-check after locking in case /cancel or another message changed the flow.
            latest = state.get_rename_session(user_id)
            if latest and latest["state"] == "waiting_file":
                return await receive_rename_file(client, event, user_id, chat_id)
            return True

    if session and session["state"] in {"waiting_name", "confirming"}:
        await client.send_message(
            chat_id,
            "✏️ A file is already waiting for a new name. Send the filename as text, or cancel that rename first.",
            buttons=[[Button.inline("❌ Cancel Rename", b"rename:cancel")]],
        )
        return True

    if not info:
        return False

    if is_pdf_file(info):
        merge_session = state.get_merge_session(user_id)
        if merge_session and merge_session["state"] == "collecting":
            return await receive_merge_pdf(client, event, user_id, chat_id)
        await client.send_message(
            chat_id,
            "🔀 To merge PDFs, tap <b>Merge PDFs</b> first, then send the PDF files one by one.\n"
            "To rename this file instead, tap <b>Rename File</b> from the home menu.",
            buttons=[[Button.inline("🔀 Merge PDFs", b"merge:start"), Button.inline("✏️ Rename File", b"rename:start")],
                     [Button.inline("🏠 Home", b"menu:home")]],
        )
        return True

    merge_session = state.get_merge_session(user_id)
    if merge_session and merge_session["state"] == "collecting" and is_supported_image(info):
        await client.send_message(
            chat_id,
            "🔀 Your merge session only accepts <b>PDF files</b>. Send PDFs, or cancel the merge first.",
            buttons=merge_keyboard("collecting"),
        )
        return True

    if not is_supported_image(info):
        job = state.get_active_job(user_id)
        if job and job["status"] == "collecting":
            await client.send_message(
                chat_id,
                "📸 This PDF job only accepts images. For PDFs, ZIPs, videos and other files, use <b>Rename File</b> from the home menu.",
                buttons=home_keyboard(user_id in ADMIN_IDS),
            )
            return True
        return False

    if info["size_bytes"] and info["size_bytes"] > MAX_FILE_SIZE_BYTES:
        await client.send_message(chat_id, f"⛔ Image too large: {human_size(info['size_bytes'])}. Configured limit: {human_size(MAX_FILE_SIZE_BYTES)}.")
        return True

    async with user_locks.setdefault(user_id, asyncio.Lock()):
        # Refresh after acquiring the per-user lock because another update may have changed the job.
        job = state.get_active_job(user_id)
        if not job:
            await client.send_message(
                chat_id,
                "📸 To collect photos, tap <b>JPG → PDF</b> first, then send/forward the batches.\n"
                "I will keep adding images until you press <b>Finish & Create PDF</b>.",
                buttons=home_keyboard(user_id in ADMIN_IDS),
            )
            return True
        if job["status"] != "collecting":
            await client.send_message(
                chat_id,
                f"⏳ Your current PDF job is <b>{job['status']}</b>. Start/resume collection after it finishes, or use /cancel when collection is active.",
                buttons=pdf_job_keyboard(job["status"]),
            )
            return True

        job_id = int(job["job_id"])
        current_count = state.count_job_photos(job_id)
        if current_count >= MAX_IMAGES_PER_PDF:
            await client.send_message(
                chat_id,
                f"⚠️ This job reached MAX_IMAGES_PER_PDF ({MAX_IMAGES_PER_PDF:,}). Finish this PDF or increase that Railway Variable.",
                buttons=pdf_job_keyboard("collecting"),
            )
            return True

        ext = info["extension"] or ".jpg"
        if len(ext) > 12 or not ext.startswith("."):
            ext = ".jpg"
        folder = Path(job.get("folder") or (JOBS_DIR / f"job_{job_id}"))
        folder.mkdir(parents=True, exist_ok=True)
        destination = folder / f"msg_{int(event.message.id):010d}_{uuid.uuid4().hex[:8]}{ext}"
    download_progress = None
    if int(info.get("size_bytes") or 0) >= 20 * 1024 * 1024:
        status_message = await client.send_message(
            chat_id,
            "<b>📥 DOWNLOADING IMAGE TO BOT</b>\n"
            f"🖼️ <code>{html.escape(info['original_name'][:100])}</code>\n"
            "Image processing begins after the file reaches the bot server.",
            buttons=pdf_job_keyboard("collecting"),
        )
        download_progress = UploadProgress(
            client, chat_id, status_message.id, "DOWNLOADING IMAGE TO BOT",
            f"🖼️ <code>{html.escape(info['original_name'][:100])}</code>", pdf_job_keyboard("collecting"),
        )
        await download_progress.show(0, int(info.get("size_bytes") or 0), immediate=True)
    try:
        async with downloading(user_id):
            async with _DOWNLOAD_SLOTS:
                if int(info.get("size_bytes") or 0) >= 20 * 1024 * 1024:
                    downloaded = await download_media_fast(
                        client, event.message, destination, int(info["size_bytes"]), download_progress.feed,
                    )
                else:
                    downloaded = await client.download_media(event.message, file=str(destination))
            if download_progress:
                await download_progress.close()
            if not downloaded:
                raise RuntimeError("Telegram did not return a downloaded image path.")
            downloaded_path = Path(str(downloaded))
            if downloaded_path != destination and downloaded_path.exists():
                os.replace(downloaded_path, destination)
            if not destination.is_file():
                if downloaded_path.is_file():
                    destination = downloaded_path
                else:
                    raise FileNotFoundError("Downloaded image file was not found.")

            valid, reason = validate_image_file(destination)
            if not valid:
                destination.unlink(missing_ok=True)
                await client.send_message(chat_id, f"⚠️ Skipped invalid image <code>{int(event.message.id)}</code>. {reason or ''}")
                return True

            async with user_locks.setdefault(user_id, asyncio.Lock()):
                size_bytes = destination.stat().st_size
                if size_bytes > MAX_FILE_SIZE_BYTES:
                    destination.unlink(missing_ok=True)
                    await client.send_message(chat_id, f"⛔ Image exceeds configured limit ({human_size(size_bytes)}). It was not added.")
                    return True

                inserted = state.add_job_photo(
                    job_id, int(event.message.id), str(destination), info["original_name"], size_bytes
                )
                if not inserted:
                    destination.unlink(missing_ok=True)
                    return True

                count = state.count_job_photos(job_id)
                fresh = state.get_job(job_id) or job
                # Coalesced dashboard edit: hundreds of forwarded photos become a
                # handful of updates instead of an edit flood.
                await debounced_edit(
                    client,
                    int(fresh["chat_id"]),
                    fresh.get("status_message_id"),
                    pdf_dashboard_text(fresh, count, int(fresh.get("total_input_bytes") or 0)),
                    pdf_job_keyboard("collecting"),
                    immediate=(count == 1),
                )
                log.info("Added image %s to PDF job %s (%s total)", event.message.id, job_id, count)
    except Exception as exc:
        log.exception("Could not add image to PDF job %s", job_id)
        destination.unlink(missing_ok=True)
        await client.send_message(
            chat_id,
            f"❌ Could not download this image: {html.escape(str(exc)[:250])}",
            buttons=pdf_job_keyboard("collecting"),
        )
    return True
