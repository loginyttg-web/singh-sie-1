"""Photo collection and PDF job lifecycle."""
from __future__ import annotations

import asyncio
import logging
import shutil
from pathlib import Path

from telethon import Button

from config import JOBS_DIR, MAX_IMAGES_PER_PDF, MAX_OUTPUT_SIZE_BYTES
from services.file_validation import safe_new_filename
from services.job_queue import queue_snapshot, run_queued
from services import file_state as state
from keyboards.menus import pdf_job_keyboard
from services.pdf_service import create_pdf
from services.fast_upload import send_file_fast
from services.inflight import wait_for_downloads
from services.ui import (
    UploadProgress,
    answer_callback,
    debounced_edit,
    edit_message_safe,
    human_size,
    pdf_dashboard_text,
    repost_status,
    safe_html,
)

log = logging.getLogger(__name__)


def _job_folder(job: dict) -> Path:
    return Path(job["folder"] or (JOBS_DIR / f"job_{job['job_id']}"))


async def _show_job(client, event, job: dict, *, edit: bool = True) -> int:
    count = state.count_job_photos(int(job["job_id"]))
    fresh = state.get_job(int(job["job_id"])) or job
    text = pdf_dashboard_text(fresh, count, int(fresh.get("total_input_bytes") or 0))
    buttons = pdf_job_keyboard(fresh["status"])
    msg_id = getattr(event, "message_id", None)
    if edit and msg_id:
        if await edit_message_safe(client, int(event.chat_id), int(msg_id), text, buttons):
            state.update_job(int(job["job_id"]), status_message_id=int(msg_id))
            return int(msg_id)
    message = await client.send_message(int(event.chat_id), text, buttons=buttons, link_preview=False)
    state.update_job(int(job["job_id"]), status_message_id=message.id)
    return int(message.id)


async def start_or_resume_job(client, event, user_id: int, chat_id: int) -> None:
    job = state.get_active_job(user_id)
    if job and job["status"] in {"collecting", "processing", "failed"}:
        await _show_job(client, event, job, edit=True)
        return

    job_id = state.create_job(user_id, chat_id)
    folder = JOBS_DIR / f"job_{job_id}"
    folder.mkdir(parents=True, exist_ok=True)
    output = folder / f"PDF-{job_id:04d}.pdf"
    state.update_job(job_id, folder=str(folder), output_path=str(output))
    job = state.get_job(job_id) or {"job_id": job_id, "status": "collecting", "folder": str(folder), "total_images": 0}
    await _show_job(client, event, job, edit=True)


async def refresh_job_status(client, job_id: int) -> None:
    job = state.get_job(job_id)
    if not job:
        return
    count = state.count_job_photos(job_id)
    text = pdf_dashboard_text(job, count, int(job.get("total_input_bytes") or 0))
    buttons = pdf_job_keyboard(job["status"])
    await edit_message_safe(client, int(job["chat_id"]), job.get("status_message_id"), text, buttons)


async def handle_pdf_callback(client, event, action: str, user_id: int, chat_id: int, user_locks, job_tasks) -> bool:
    if not action.startswith("pdf:"):
        return False
    operation = action.split(":", 1)[1]

    if operation == "new":
        await answer_callback(event)
        await start_or_resume_job(client, event, user_id, chat_id)
        return True

    job = state.get_active_job(user_id)
    if not job:
        await answer_callback(event, "No active PDF job.", alert=True)
        await event.edit("No active PDF job found. Start a new one below.", buttons=[[Button.inline("📸 Start JPG → PDF", b"pdf:new")], [Button.inline("🏠 Home", b"menu:home")]])
        return True
    job_id = int(job["job_id"])

    if operation == "refresh":
        # Re-render the dashboard in place with the latest counts and size.
        await answer_callback(event, "🔄 Updated")
        await _show_job(client, event, job, edit=True)
        return True

    if operation == "view":
        await answer_callback(event)
        photos = state.list_job_photos(job_id)
        first = photos[0]["original_name"] if photos else "—"
        last = photos[-1]["original_name"] if photos else "—"
        text = (
            "<b>👀 PDF JOB DETAILS</b>\n━━━━━━━━━━━━━━━━━━\n"
            f"🆔 Job: <code>PDF-{job_id:04d}</code>\n"
            f"🖼️ Collected photos: <b>{len(photos):,}</b>\n"
            f"📦 Total image size: <b>{human_size(int(job.get('total_input_bytes') or 0))}</b>\n"
            f"🔢 Page order: <b>Telegram message order</b>\n"
            f"⬆️ First: <code>{safe_html(first)}</code>\n"
            f"⬇️ Last: <code>{safe_html(last)}</code>"
        )
        await event.edit(text, buttons=pdf_job_keyboard(job["status"]))
        state.update_job(job_id, status_message_id=int(event.message_id))
        return True

    if operation == "undo":
        # Cheap pre-checks keep the toast instant; the lock re-checks afterwards.
        if job["status"] not in {"collecting", "failed"}:
            await answer_callback(event, "Photos can only be removed before processing.", alert=True)
            return True
        if state.count_job_photos(job_id) == 0:
            await answer_callback(event, "There are no photos to remove.", alert=True)
            return True
        await answer_callback(event, "↩️ Removing last photo…")
        async with user_locks.setdefault(user_id, asyncio.Lock()):
            job = state.get_job(job_id, user_id)
            if not job or job["status"] not in {"collecting", "failed"}:
                return True
            removed = state.remove_last_photo(job_id)
            if not removed:
                return True
            Path(removed["path"]).unlink(missing_ok=True)
            if job["status"] == "failed":
                old_output = job.get("output_path")
                if old_output:
                    Path(old_output).unlink(missing_ok=True)
                state.update_job(job_id, status="collecting", output_path=None, error_text=None)
            await refresh_job_status(client, job_id)
        return True

    if operation == "cancel":
        if job["status"] not in {"collecting", "failed", "naming"}:
            await answer_callback(event, "This job can no longer be cancelled from collection mode.", alert=True)
            return True
        await answer_callback(event, "🗑️ Cancelling job…")
        async with user_locks.setdefault(user_id, asyncio.Lock()):
            job = state.get_job(job_id, user_id)
            if not job or job["status"] not in {"collecting", "failed", "naming"}:
                return True
            folder = _job_folder(job)
            shutil.rmtree(folder, ignore_errors=True)
            state.clear_job_photos(job_id)
            state.update_job(job_id, status="cancelled", total_images=0, total_input_bytes=0, error_text=None)
            await event.edit(
                f"✅ <b>PDF job PDF-{job_id:04d} cancelled.</b>\nTemporary images were removed.",
                buttons=[[Button.inline("📸 New PDF", b"pdf:new"), Button.inline("🏠 Home", b"menu:home")]],
            )
        return True

    if operation == "finish":
        if job["status"] != "collecting":
            await answer_callback(event, "This job is not ready to finish.", alert=True)
            return True
        if state.count_job_photos(job_id) == 0:
            await answer_callback(event, "Send at least one image first.", alert=True)
            return True
        # Ask for the file name BEFORE any heavy work, so the PDF is never rebuilt just to rename it.
        await answer_callback(event, "✍️ Name please…")
        await wait_for_downloads(user_id)
        async with user_locks.setdefault(user_id, asyncio.Lock()):
            job = state.get_job(job_id, user_id)
            if not job or job["status"] != "collecting":
                return True
            if state.count_job_photos(job_id) == 0:
                return True
            await ask_pdf_name(client, job_id)
        return True

    if operation == "usedefault":
        if job["status"] != "naming":
            await answer_callback(event, "This job is not waiting for a name.", alert=True)
            return True
        await answer_callback(event, "⏳ Building your PDF…")
        async with user_locks.setdefault(user_id, asyncio.Lock()):
            job = state.get_job(job_id, user_id)
            if not job or job["status"] != "naming":
                return True
            await start_pdf_processing(client, job_id, default_pdf_stem(job_id), job_tasks)
        return True

    if operation == "stop":
        task = job_tasks.get(job_id)
        if job["status"] != "processing" or task is None or task.done():
            await answer_callback(event, "Nothing is running for this job.", alert=True)
            return True
        await answer_callback(event, "⏹ Stopping…")
        await stop_pdf_job(client, job_id, job_tasks)
        return True

    if operation == "retry":
        if job["status"] != "failed":
            await answer_callback(event, "There is no failed job to retry.", alert=True)
            return True
        if state.count_job_photos(job_id) == 0:
            await answer_callback(event, "No saved photos remain in this job.", alert=True)
            return True
        await answer_callback(event, "🔁 Retrying…")
        async with user_locks.setdefault(user_id, asyncio.Lock()):
            job = state.get_job(job_id, user_id)
            if not job or job["status"] != "failed":
                return True
            if state.count_job_photos(job_id) == 0:
                return True
            await start_pdf_processing(client, job_id, job.get("pdf_name") or default_pdf_stem(job_id), job_tasks)
        return True

    await answer_callback(event)
    return True


def default_pdf_stem(job_id: int) -> str:
    return f"PDF-{job_id:04d}"


async def ask_pdf_name(client, job_id: int) -> None:
    job = state.get_job(job_id)
    if not job:
        return
    state.update_job(job_id, status="naming", error_text=None)
    count = state.count_job_photos(job_id)
    text = (
        "<b>✍️ NAME YOUR PDF</b>\n━━━━━━━━━━━━━━━━━━\n"
        f"🖼️ Images ready: <b>{count:,}</b>\n\n"
        "Type the file name (without .pdf) and send it.\n"
        "Example: <code>Invoice-Jan</code>\n\n"
        f"Or tap <b>Use Default Name</b> → <code>{default_pdf_stem(job_id)}.pdf</code>"
    )
    msg_id = await repost_status(client, int(job["chat_id"]), job.get("status_message_id"), text, pdf_job_keyboard("naming"))
    state.update_job(job_id, status_message_id=msg_id)


async def receive_pdf_name(client, event, user_id: int, chat_id: int, raw_text: str, user_locks, job_tasks) -> None:
    """Handle the typed file name for a job waiting in the 'naming' step."""
    job = state.get_active_job(user_id)
    if not job or job["status"] != "naming":
        return
    try:
        stem = Path(safe_new_filename(raw_text, "PDF.pdf")).stem.strip()[:120]
    except ValueError as exc:
        await client.send_message(
            chat_id, f"⚠️ {safe_html(str(exc), 200)}\nSend a valid name, or tap Use Default Name.",
            buttons=pdf_job_keyboard("naming"),
        )
        return
    async with user_locks.setdefault(user_id, asyncio.Lock()):
        job = state.get_job(int(job["job_id"]), user_id)
        if not job or job["status"] != "naming":
            return
        await start_pdf_processing(client, int(job["job_id"]), stem, job_tasks)


async def start_pdf_processing(client, job_id: int, stem: str, job_tasks: dict) -> None:
    """Set the final name, post a fresh progress message at the bottom, and queue the build."""
    job = state.get_job(job_id)
    if not job:
        return
    folder = _job_folder(job)
    folder.mkdir(parents=True, exist_ok=True)
    output = folder / f"{stem}.pdf"
    previous = job.get("output_path")
    if previous and Path(previous) != output:
        Path(previous).unlink(missing_ok=True)
    state.update_job(job_id, status="processing", pdf_name=stem, output_path=str(output), error_text=None)

    running, waiting, limit = queue_snapshot()
    if running < limit and waiting == 0:
        queue_line = "▶️ Starting now"
    else:
        queue_line = f"⏳ Queue position <b>#{waiting + 1}</b> · {running} job(s) running"
    text = (
        "<b>⚙️ PDF JOB STARTED</b>\n━━━━━━━━━━━━━━━━━━\n"
        f"🆔 Job: <code>PDF-{job_id:04d}</code>\n"
        f"📄 Name: <code>{safe_html(stem + '.pdf', 120)}</code>\n"
        f"🖼️ Images: <b>{state.count_job_photos(job_id):,}</b>\n"
        f"{queue_line}\n\n"
        "Arranging pages in order, then creating and uploading one PDF…"
    )
    msg_id = await repost_status(client, int(job["chat_id"]), job.get("status_message_id"), text, pdf_job_keyboard("processing"))
    state.update_job(job_id, status_message_id=msg_id)

    if job_id not in job_tasks or job_tasks[job_id].done():
        job_tasks[job_id] = asyncio.create_task(
            run_queued(f"pdf_{job_id}", lambda: process_pdf_job(client, job_id, job_tasks))
        )


async def stop_pdf_job(client, job_id: int, job_tasks: dict) -> None:
    """Cancel a running/queued build. Photos are kept so the user can finish again."""
    task = job_tasks.get(job_id)
    if task and not task.done():
        task.cancel()
    state.update_job(job_id, status="collecting", error_text=None)
    job = state.get_job(job_id)
    if not job:
        return
    text = (
        "<b>⏹ PDF JOB STOPPED</b>\n━━━━━━━━━━━━━━━━━━\n"
        f"🆔 Job: <code>PDF-{job_id:04d}</code>\n"
        f"🖼️ Photos kept: <b>{state.count_job_photos(job_id):,}</b>\n\n"
        "Add/remove photos if needed, then tap <b>Finish & Name PDF</b> again."
    )
    msg_id = await repost_status(client, int(job["chat_id"]), job.get("status_message_id"), text, pdf_job_keyboard("collecting"))
    state.update_job(job_id, status_message_id=msg_id)


async def process_pdf_job(client, job_id: int, job_tasks: dict) -> None:
    """Generate a single PDF, upload it, then remove successful-job temporary files."""
    try:
        job = state.get_job(job_id)
        if not job:
            return
        folder = _job_folder(job)
        folder.mkdir(parents=True, exist_ok=True)
        photos = state.list_job_photos(job_id)
        if not photos:
            raise ValueError("No images remain in this job.")
        image_count = len(photos)
        output_path = Path(job.get("output_path") or (folder / f"PDF-{job_id:04d}.pdf"))
        state.update_job(job_id, output_path=str(output_path))

        # Reuse a previously completed output on retry (for example, if Telegram upload failed).
        if not output_path.is_file() or output_path.stat().st_size == 0:
            await edit_message_safe(
                client, int(job["chat_id"]), job.get("status_message_id"),
                "<b>⚙️ BUILDING PDF</b>\n━━━━━━━━━━━━━━━━━━\n"
                f"🆔 Job: <code>PDF-{job_id:04d}</code>\n"
                f"Validating and arranging <b>{image_count:,}</b> images in message order…",
                pdf_job_keyboard("processing"),
            )
            try:
                await client.send_chat_action(int(job["chat_id"]), "typing")
            except Exception:
                pass
            paths = [row["path"] for row in photos]
            await asyncio.to_thread(create_pdf, paths, output_path, True)

        if not output_path.is_file():
            raise RuntimeError("The PDF output was not created.")
        output_size = output_path.stat().st_size
        if output_size > MAX_OUTPUT_SIZE_BYTES:
            raise ValueError(
                f"The finished PDF is {human_size(output_size)}, above the configured Telegram output limit "
                f"({human_size(MAX_OUTPUT_SIZE_BYTES)}). Remove some photos and retry."
            )

        progress = UploadProgress(
            client, int(job["chat_id"]), job.get("status_message_id"),
            "UPLOADING PDF TO TELEGRAM",
            f"🆔 Job: <code>PDF-{job_id:04d}</code> · 🖼️ <b>{image_count:,}</b> pages",
            pdf_job_keyboard("processing"),
        )
        await progress.show(0, output_size, immediate=True)

        await send_file_fast(
            client, int(job["chat_id"]),
            output_path,
            caption=(
                f"✅ <b>PDF CREATED SUCCESSFULLY</b>\n"
                f"📄 Job: <code>PDF-{job_id:04d}</code>\n"
                f"🖼️ Pages: <b>{image_count:,}</b>\n"
                f"📦 Size: <b>{human_size(output_size)}</b>\n"
                "🔢 Sorted by Telegram message order"
            ),
            force_document=True,
            part_size_kb=512,
            progress_callback=progress.feed,
        )
        await progress.close()

        state.update_job(job_id, status="completed", total_images=image_count, total_input_bytes=0, error_text=None)
        state.record_pdf_success(int(job["user_id"]), image_count)
        state.clear_job_photos(job_id)
        shutil.rmtree(folder, ignore_errors=True)
        await edit_message_safe(
            client,
            int(job["chat_id"]),
            job.get("status_message_id"),
            "<b>✅ PDF SENT SUCCESSFULLY</b>\n━━━━━━━━━━━━━━━━━━\n"
            f"Job: <code>PDF-{job_id:04d}</code>\n"
            f"🖼️ Pages created: <b>{image_count:,}</b>\n"
            f"📦 PDF size: <b>{human_size(output_size)}</b>\n\n"
            "Your PDF is in the chat above. Temporary job images have been cleaned up.",
            [[Button.inline("📸 Create Another PDF", b"pdf:new"), Button.inline("🏠 Home", b"menu:home")]],
        )
    except asyncio.CancelledError:
        # Stopped by the user: drop the partial output. stop_pdf_job restores the collecting state.
        job = state.get_job(job_id)
        if job and job.get("output_path"):
            Path(job["output_path"]).unlink(missing_ok=True)
        raise
    except Exception as exc:
        log.exception("PDF job %s failed", job_id)
        job = state.get_job(job_id)
        if job:
            error = str(exc)[:800]
            state.update_job(job_id, status="failed", error_text=error)
            count = state.count_job_photos(job_id)
            fresh = state.get_job(job_id) or job
            await edit_message_safe(
                client, int(job["chat_id"]), job.get("status_message_id"),
                pdf_dashboard_text(fresh, count, int(fresh.get("total_input_bytes") or 0)),
                pdf_job_keyboard("failed"),
            )
    finally:
        current = asyncio.current_task()
        if job_tasks.get(job_id) is current:
            job_tasks.pop(job_id, None)


async def cancel_collecting_job(client, user_id: int, chat_id: int, notify: bool = True) -> bool:
    job = state.get_active_job(user_id)
    if not job or job["status"] not in {"collecting", "failed", "naming"}:
        return False
    job_id = int(job["job_id"])
    shutil.rmtree(_job_folder(job), ignore_errors=True)
    state.clear_job_photos(job_id)
    state.update_job(job_id, status="cancelled", total_images=0, total_input_bytes=0, error_text=None)
    if notify:
        await client.send_message(chat_id, f"✅ PDF job <code>PDF-{job_id:04d}</code> cancelled.")
    return True
