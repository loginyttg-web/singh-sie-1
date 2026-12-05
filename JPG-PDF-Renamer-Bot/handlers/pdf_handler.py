"""Photo collection and PDF job lifecycle."""
from __future__ import annotations

import asyncio
import logging
import shutil
import time
from pathlib import Path

from telethon import Button

from config import JOBS_DIR, MAX_IMAGES_PER_PDF, MAX_OUTPUT_SIZE_BYTES, PROGRESS_UPDATE_EVERY
from services import file_state as state
from keyboards.menus import home_keyboard, pdf_job_keyboard
from services.pdf_service import create_pdf
from services.inflight import wait_for_downloads
from services.ui import edit_message_safe, human_size, pdf_dashboard_text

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
        await start_or_resume_job(client, event, user_id, chat_id)
        return True

    job = state.get_active_job(user_id)
    if not job:
        await event.edit("No active PDF job found. Start a new one below.", buttons=[[Button.inline("📸 Start JPG → PDF", b"pdf:new")], [Button.inline("🏠 Home", b"menu:home")]])
        return True
    job_id = int(job["job_id"])

    if operation == "view":
        photos = state.list_job_photos(job_id)
        first = photos[0]["original_name"] if photos else "—"
        last = photos[-1]["original_name"] if photos else "—"
        text = (
            "<b>👀 PDF JOB DETAILS</b>\n━━━━━━━━━━━━━━━━━━\n"
            f"🆔 Job: <code>PDF-{job_id:04d}</code>\n"
            f"🖼️ Collected photos: <b>{len(photos):,}</b>\n"
            f"📦 Total image size: <b>{human_size(int(job.get('total_input_bytes') or 0))}</b>\n"
            f"🔢 Page order: <b>Telegram message order</b>\n"
            f"⬆️ First: <code>{_safe_html(first)}</code>\n"
            f"⬇️ Last: <code>{_safe_html(last)}</code>"
        )
        await event.edit(text, buttons=pdf_job_keyboard(job["status"]))
        state.update_job(job_id, status_message_id=int(event.message_id))
        return True

    if operation == "undo":
        async with user_locks.setdefault(user_id, asyncio.Lock()):
            job = state.get_job(job_id, user_id)
            if not job or job["status"] not in {"collecting", "failed"}:
                await event.answer("Photos can only be removed before processing.", alert=True)
                return True
            removed = state.remove_last_photo(job_id)
            if not removed:
                await event.answer("There are no photos to remove.", alert=True)
                return True
            Path(removed["path"]).unlink(missing_ok=True)
            if job["status"] == "failed":
                old_output = job.get("output_path")
                if old_output:
                    Path(old_output).unlink(missing_ok=True)
                state.update_job(job_id, status="collecting", output_path=None, error_text=None)
            await event.answer("Last photo removed.")
            await refresh_job_status(client, job_id)
        return True

    if operation == "cancel":
        async with user_locks.setdefault(user_id, asyncio.Lock()):
            job = state.get_job(job_id, user_id)
            if not job or job["status"] not in {"collecting", "failed"}:
                await event.answer("This job can no longer be cancelled from collection mode.", alert=True)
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
        # Let photos that are still downloading land in the job first.
        await wait_for_downloads(user_id)
        async with user_locks.setdefault(user_id, asyncio.Lock()):
            job = state.get_job(job_id, user_id)
            if not job or job["status"] != "collecting":
                await event.answer("This job is not ready to finish.", alert=True)
                return True
            count = state.count_job_photos(job_id)
            if count == 0:
                await event.answer("Send at least one image first.", alert=True)
                return True
            state.update_job(job_id, status="processing", status_message_id=int(event.message_id), error_text=None)
            try:
                await event.edit(
                    "<b>⚙️ PDF JOB QUEUED</b>\n━━━━━━━━━━━━━━━━━━\n"
                    f"🆔 Job: <code>PDF-{job_id:04d}</code>\n"
                    f"🖼️ Images: <b>{count:,}</b>\n\n"
                    "Preparing pages in Telegram message order, then creating and uploading one PDF…",
                    buttons=pdf_job_keyboard("processing"),
                )
            except Exception:
                log.exception("Could not edit PDF start message for job %s", job_id)
            if job_id not in job_tasks or job_tasks[job_id].done():
                job_tasks[job_id] = asyncio.create_task(process_pdf_job(client, job_id, job_tasks))
        return True

    if operation == "retry":
        async with user_locks.setdefault(user_id, asyncio.Lock()):
            job = state.get_job(job_id, user_id)
            if not job or job["status"] != "failed":
                await event.answer("There is no failed job to retry.", alert=True)
                return True
            count = state.count_job_photos(job_id)
            if count == 0:
                await event.answer("No saved photos remain in this job.", alert=True)
                return True
            state.update_job(job_id, status="processing", status_message_id=int(event.message_id), error_text=None)
            try:
                await event.edit(
                    "<b>🔁 RETRYING PDF JOB</b>\n"
                    f"Job: <code>PDF-{job_id:04d}</code> · Photos: <b>{count:,}</b>",
                    buttons=pdf_job_keyboard("processing"),
                )
            except Exception:
                log.exception("Could not edit PDF retry message for job %s", job_id)
            if job_id not in job_tasks or job_tasks[job_id].done():
                job_tasks[job_id] = asyncio.create_task(process_pdf_job(client, job_id, job_tasks))
        return True
    return True


def _safe_html(value: str) -> str:
    import html
    return html.escape(str(value)[:80])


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
                f"Job: <code>PDF-{job_id:04d}</code>\n"
                f"Validating and arranging <b>{image_count:,}</b> images in message order…",
                pdf_job_keyboard("processing"),
            )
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

        last_progress_edit = [0.0]
        progress_tasks: list[asyncio.Task] = []

        async def publish_progress(current: int, total: int) -> None:
            if total <= 0:
                return
            percent = min(100, int(current * 100 / total))
            await edit_message_safe(
                client,
                int(job["chat_id"]),
                job.get("status_message_id"),
                "<b>📤 UPLOADING PDF TO TELEGRAM</b>\n━━━━━━━━━━━━━━━━━━\n"
                f"🆔 Job: <code>PDF-{job_id:04d}</code>\n"
                f"📦 Size: <b>{human_size(total)}</b>\n"
                f"⬆️ Progress: <b>{percent}%</b>\n"
                f"<code>{'█' * (percent // 5)}{'░' * (20 - percent // 5)}</code>",
                pdf_job_keyboard("processing"),
            )

        def upload_callback(current: int, total: int) -> None:
            now = time.monotonic()
            if current >= total or now - last_progress_edit[0] >= 3:
                last_progress_edit[0] = now
                progress_tasks.append(asyncio.create_task(publish_progress(current, total)))

        await client.send_file(
            int(job["chat_id"]),
            str(output_path),
            caption=(
                f"✅ <b>PDF CREATED SUCCESSFULLY</b>\n"
                f"📄 Job: <code>PDF-{job_id:04d}</code>\n"
                f"🖼️ Pages: <b>{image_count:,}</b>\n"
                f"📦 Size: <b>{human_size(output_size)}</b>\n"
                "🔢 Sorted by Telegram message order"
            ),
            force_document=True,
            progress_callback=upload_callback,
        )
        if progress_tasks:
            await asyncio.gather(*progress_tasks, return_exceptions=True)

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
    if not job or job["status"] not in {"collecting", "failed"}:
        return False
    job_id = int(job["job_id"])
    shutil.rmtree(_job_folder(job), ignore_errors=True)
    state.clear_job_photos(job_id)
    state.update_job(job_id, status="cancelled", total_images=0, total_input_bytes=0, error_text=None)
    if notify:
        await client.send_message(chat_id, f"✅ PDF job <code>PDF-{job_id:04d}</code> cancelled.")
    return True
