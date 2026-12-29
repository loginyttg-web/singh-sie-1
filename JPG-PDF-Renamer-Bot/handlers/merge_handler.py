"""Merge PDFs workflow: collect PDFs → validate → merge → send one PDF.

Speed rules (same as the rest of the bot):

- Every button branch acknowledges the callback query before any slow work.
- Collection updates use the debounced editor so batch forwards never flood
  Telegram's edit rate limits.
- Upload progress is coalesced through ``UploadProgress``.
"""
from __future__ import annotations

import asyncio
import html
import logging
import os
import shutil
import uuid
from pathlib import Path

from telethon import Button

from config import JOBS_DIR, MAX_FILE_SIZE_BYTES, MAX_OUTPUT_SIZE_BYTES, MAX_PDFS_PER_MERGE
from services import file_state as state
from keyboards.menus import merge_keyboard
from services.file_validation import message_file_info, safe_new_filename
from services.job_queue import queue_snapshot, run_queued
from services.pdf_merge_service import validate_pdf_file, merge_pdfs
from services.inflight import downloading, wait_for_downloads
from services.fast_transfer import download_message_media
from services.fast_upload import send_file_fast
from services.ui import repost_status
from services.ui import (
    UploadProgress,
    answer_callback,
    debounced_edit,
    edit_message_safe,
    human_size,
    merge_dashboard_text,
    safe_html,
)

log = logging.getLogger(__name__)


def _session_folder(session: dict) -> Path:
    folder = session.get("folder")
    if folder:
        return Path(folder)
    return JOBS_DIR / f"merge_{int(session['user_id'])}"


async def _show_merge(client, event, session: dict, *, edit: bool = True) -> int:
    count = state.count_merge_files(int(session["user_id"]))
    fresh = state.get_merge_session(int(session["user_id"])) or session
    text = merge_dashboard_text(
        fresh, count,
        int(fresh.get("total_input_bytes") or 0),
        int(fresh.get("total_pages") or 0),
    )
    buttons = merge_keyboard(fresh["state"])
    msg_id = getattr(event, "message_id", None)
    if edit and msg_id:
        if await edit_message_safe(client, int(event.chat_id), int(msg_id), text, buttons):
            state.update_merge_session(int(session["user_id"]), status_message_id=int(msg_id))
            return int(msg_id)
    message = await client.send_message(int(event.chat_id), text, buttons=buttons, link_preview=False)
    state.update_merge_session(int(session["user_id"]), status_message_id=message.id)
    return int(message.id)


async def start_merge(client, event, user_id: int, chat_id: int) -> None:
    session = state.get_merge_session(user_id)
    if session and session["state"] in {"collecting", "processing", "failed"}:
        await _show_merge(client, event, session, edit=True)
        return

    folder = JOBS_DIR / f"merge_{user_id}_{uuid.uuid4().hex[:8]}"
    folder.mkdir(parents=True, exist_ok=True)
    state.set_merge_session(user_id, chat_id, "collecting", folder=str(folder))
    session = state.get_merge_session(user_id) or {"user_id": user_id, "state": "collecting"}
    await _show_merge(client, event, session, edit=True)


async def receive_merge_pdf(client, event, user_id: int, chat_id: int) -> bool:
    """Consume an incoming PDF message while a merge session is collecting."""
    session = state.get_merge_session(user_id)
    if not session or session["state"] != "collecting":
        return False

    info = message_file_info(event.message)
    if not info:
        await client.send_message(chat_id, "I could not detect a downloadable file. Please send the PDF again as an attachment.", buttons=merge_keyboard("collecting"))
        return True
    if info["size_bytes"] and info["size_bytes"] > MAX_FILE_SIZE_BYTES:
        await client.send_message(
            chat_id,
            f"⛔ PDF is {human_size(info['size_bytes'])}; the configured maximum is {human_size(MAX_FILE_SIZE_BYTES)}. Send a smaller PDF.",
            buttons=merge_keyboard("collecting"),
        )
        return True

    count = state.count_merge_files(user_id)
    if count >= MAX_PDFS_PER_MERGE:
        await client.send_message(
            chat_id,
            f"⚠️ This merge reached MAX_PDFS_PER_MERGE ({MAX_PDFS_PER_MERGE:,}). Merge these PDFs or cancel and start a new merge.",
            buttons=merge_keyboard("collecting"),
        )
        return True

    folder = _session_folder(session)
    folder.mkdir(parents=True, exist_ok=True)
    destination = folder / f"msg_{int(event.message.id):010d}_{uuid.uuid4().hex[:8]}.pdf"

    download_progress = None
    if int(info.get("size_bytes") or 0) >= 20 * 1024 * 1024:
        status_message = await client.send_message(
            chat_id,
            "<b>📥 DOWNLOADING PDF TO BOT</b>\n"
            f"📄 <code>{safe_html(info['original_name'], 100)}</code>\n"
            "The file is transferring to the bot server; validation starts after download.",
            buttons=merge_keyboard("collecting"),
        )
        download_progress = UploadProgress(
            client, chat_id, status_message.id, "DOWNLOADING PDF TO BOT",
            f"📄 <code>{safe_html(info['original_name'], 100)}</code>", merge_keyboard("collecting"),
        )
        await download_progress.show(0, int(info.get("size_bytes") or 0), immediate=True)

    try:
        # Keep the inflight counter active until the PDF is recorded in state, so
        # "Merge & Send" (wait_for_downloads) never misses a PDF still landing.
        async with downloading(user_id):
            downloaded = await download_message_media(
                client, event.message, destination, int(info.get("size_bytes") or 0),
                download_progress.feed if download_progress else None,
            )
            if download_progress:
                await download_progress.close()
            if not downloaded:
                raise RuntimeError("Telegram did not return a downloaded PDF path.")
            downloaded_path = Path(str(downloaded))
            if downloaded_path != destination and downloaded_path.exists():
                os.replace(downloaded_path, destination)
            if not destination.is_file():
                if downloaded_path.is_file():
                    destination = downloaded_path
                else:
                    raise FileNotFoundError("Downloaded PDF file was not found.")

            actual_size = destination.stat().st_size
            if download_progress:
                await edit_message_safe(
                    client, chat_id, status_message.id,
                    "<b>🔎 VALIDATING DOWNLOADED PDF</b>\n"
                    f"📄 <code>{safe_html(info['original_name'], 100)}</code>\n"
                    f"📦 Stored: <b>{human_size(actual_size)}</b>\n"
                    "Checking PDF structure, page count, and whether it is password-protected…",
                    merge_keyboard("collecting"),
                )
            if actual_size > MAX_FILE_SIZE_BYTES:
                destination.unlink(missing_ok=True)
                await client.send_message(chat_id, f"⛔ PDF exceeds configured limit ({human_size(actual_size)}). It was not added.", buttons=merge_keyboard("collecting"))
                return True

            valid, page_count, reason = await asyncio.to_thread(validate_pdf_file, destination)
            if not valid:
                destination.unlink(missing_ok=True)
                await client.send_message(
                    chat_id,
                    f"⚠️ Skipped <code>{safe_html(info['original_name'])}</code>. {html.escape(reason or 'Invalid PDF.')}",
                    buttons=merge_keyboard("collecting"),
                )
                return True

            inserted = state.add_merge_file(
                user_id, int(event.message.id), str(destination), info["original_name"], actual_size, page_count
            )
            if not inserted:
                destination.unlink(missing_ok=True)
                return True

        count = state.count_merge_files(user_id)
        fresh = state.get_merge_session(user_id) or session
        await debounced_edit(
            client,
            int(fresh["chat_id"]),
            fresh.get("status_message_id"),
            merge_dashboard_text(
                fresh, count,
                int(fresh.get("total_input_bytes") or 0),
                int(fresh.get("total_pages") or 0),
                last_added=info["original_name"],
            ),
            merge_keyboard("collecting"),
            immediate=(count == 1),
        )
        log.info("Added PDF %s to merge session of user %s (%s total, %s pages)", event.message.id, user_id, count, page_count)
    except Exception as exc:
        log.exception("Could not add PDF to merge session of user %s", user_id)
        destination.unlink(missing_ok=True)
        await client.send_message(
            chat_id,
            f"❌ Could not download this PDF: {html.escape(str(exc)[:250])}",
            buttons=merge_keyboard("collecting"),
        )
    return True


async def handle_merge_callback(client, event, action: str, user_id: int, chat_id: int, user_locks, job_tasks) -> bool:
    if not action.startswith("merge:"):
        return False
    operation = action.split(":", 1)[1]

    if operation == "start":
        await answer_callback(event)
        await start_merge(client, event, user_id, chat_id)
        return True

    session = state.get_merge_session(user_id)
    if not session:
        await answer_callback(event, "No active merge.", alert=True)
        await event.edit("No active merge found. Start a new one below.", buttons=[[Button.inline("🔀 Start Merge PDFs", b"merge:start")], [Button.inline("🏠 Home", b"menu:home")]])
        return True

    if operation == "refresh":
        await answer_callback(event, "🔄 Updated")
        await _show_merge(client, event, session, edit=True)
        return True

    if operation == "view":
        await answer_callback(event)
        files = state.list_merge_files(user_id)
        lines = []
        for idx, item in enumerate(files[:20], start=1):
            lines.append(f"{idx}. <code>{safe_html(item['original_name'])}</code> — {int(item.get('page_count') or 0):,} pages")
        if len(files) > 20:
            lines.append(f"… and {len(files) - 20:,} more")
        text = (
            "<b>👀 MERGE DETAILS</b>\n━━━━━━━━━━━━━━━━━━\n"
            f"📄 PDFs collected: <b>{len(files):,}</b>\n"
            f"📑 Total pages: <b>{int(session.get('total_pages') or 0):,}</b>\n"
            f"📦 Total size: <b>{human_size(int(session.get('total_input_bytes') or 0))}</b>\n"
            "🔢 Page order: <b>the order you sent them</b>\n\n"
            + ("\n".join(lines) if lines else "No PDFs collected yet.")
        )
        await event.edit(text, buttons=merge_keyboard(session["state"]))
        state.update_merge_session(user_id, status_message_id=int(event.message_id))
        return True

    if operation == "undo":
        if session["state"] not in {"collecting", "failed"}:
            await answer_callback(event, "PDFs can only be removed before merging.", alert=True)
            return True
        if state.count_merge_files(user_id) == 0:
            await answer_callback(event, "There are no PDFs to remove.", alert=True)
            return True
        await answer_callback(event, "↩️ Removing last PDF…")
        async with user_locks.setdefault(user_id, asyncio.Lock()):
            session = state.get_merge_session(user_id)
            if not session or session["state"] not in {"collecting", "failed"}:
                return True
            removed = state.remove_last_merge_file(user_id)
            if not removed:
                return True
            Path(removed["path"]).unlink(missing_ok=True)
            if session["state"] == "failed":
                old_output = session.get("output_path")
                if old_output:
                    Path(old_output).unlink(missing_ok=True)
                state.update_merge_session(user_id, state="collecting", output_path=None, error_text=None)
            fresh = state.get_merge_session(user_id) or session
            await edit_message_safe(
                client, chat_id, int(event.message_id),
                merge_dashboard_text(fresh, state.count_merge_files(user_id),
                                     int(fresh.get("total_input_bytes") or 0),
                                     int(fresh.get("total_pages") or 0)),
                merge_keyboard(fresh["state"]),
            )
        return True

    if operation == "cancel":
        if session["state"] not in {"collecting", "failed", "naming"}:
            await answer_callback(event, "This merge can no longer be cancelled from collection mode.", alert=True)
            return True
        await answer_callback(event, "🗑️ Cancelling merge…")
        async with user_locks.setdefault(user_id, asyncio.Lock()):
            session = state.get_merge_session(user_id)
            if not session or session["state"] not in {"collecting", "failed", "naming"}:
                return True
            folder = _session_folder(session)
            shutil.rmtree(folder, ignore_errors=True)
            state.delete_merge_session(user_id)
            await event.edit(
                "✅ <b>Merge cancelled.</b>\nTemporary PDFs were removed.",
                buttons=[[Button.inline("🔀 New Merge", b"merge:start"), Button.inline("🏠 Home", b"menu:home")]],
            )
        return True

    if operation == "finish":
        if session["state"] != "collecting":
            await answer_callback(event, "This merge is not ready to finish.", alert=True)
            return True
        if state.count_merge_files(user_id) == 0:
            await answer_callback(event, "Send at least one PDF first.", alert=True)
            return True
        # Ask the output name BEFORE merging, so the merge never has to be redone just to rename it.
        await answer_callback(event, "✍️ Name please…")
        await wait_for_downloads(user_id)
        async with user_locks.setdefault(user_id, asyncio.Lock()):
            session = state.get_merge_session(user_id)
            if not session or session["state"] != "collecting":
                return True
            if state.count_merge_files(user_id) == 0:
                return True
            await ask_merge_name(client, user_id)
        return True

    if operation == "usedefault":
        if session["state"] != "naming":
            await answer_callback(event, "This merge is not waiting for a name.", alert=True)
            return True
        await answer_callback(event, "⏳ Merging your PDFs…")
        async with user_locks.setdefault(user_id, asyncio.Lock()):
            session = state.get_merge_session(user_id)
            if not session or session["state"] != "naming":
                return True
            await start_merge_processing(client, user_id, default_merge_stem(state.count_merge_files(user_id)), job_tasks)
        return True

    if operation == "stop":
        task = job_tasks.get(f"merge_{user_id}")
        if session["state"] != "processing" or task is None or task.done():
            await answer_callback(event, "Nothing is running for this merge.", alert=True)
            return True
        await answer_callback(event, "⏹ Stopping…")
        await stop_merge_job(client, user_id, job_tasks)
        return True

    if operation == "retry":
        if session["state"] != "failed":
            await answer_callback(event, "There is no failed merge to retry.", alert=True)
            return True
        if state.count_merge_files(user_id) == 0:
            await answer_callback(event, "No saved PDFs remain in this merge.", alert=True)
            return True
        await answer_callback(event, "🔁 Retrying…")
        async with user_locks.setdefault(user_id, asyncio.Lock()):
            session = state.get_merge_session(user_id)
            if not session or session["state"] != "failed":
                return True
            if state.count_merge_files(user_id) == 0:
                return True
            stem = session.get("output_name") or default_merge_stem(state.count_merge_files(user_id))
            await start_merge_processing(client, user_id, stem, job_tasks)
        return True

    await answer_callback(event)
    return True


def default_merge_stem(file_count: int) -> str:
    return f"Merged-{file_count}-PDFs"


async def ask_merge_name(client, user_id: int) -> None:
    session = state.get_merge_session(user_id)
    if not session:
        return
    count = state.count_merge_files(user_id)
    state.update_merge_session(user_id, state="naming", error_text=None)
    text = (
        "<b>✍️ NAME YOUR MERGED PDF</b>\n━━━━━━━━━━━━━━━━━━\n"
        f"📄 PDFs ready: <b>{count:,}</b>\n\n"
        "Type the file name (without .pdf) and send it.\n"
        "Example: <code>Final-Report</code>\n\n"
        f"Or tap <b>Use Default Name</b> → <code>{default_merge_stem(count)}.pdf</code>"
    )
    msg_id = await repost_status(client, int(session["chat_id"]), session.get("status_message_id"), text, merge_keyboard("naming"))
    state.update_merge_session(user_id, status_message_id=msg_id)


async def receive_merge_name(client, event, user_id: int, chat_id: int, raw_text: str, user_locks, job_tasks) -> None:
    """Handle the typed output name for a merge waiting in the 'naming' step."""
    session = state.get_merge_session(user_id)
    if not session or session["state"] != "naming":
        return
    try:
        stem = Path(safe_new_filename(raw_text, "Merged.pdf")).stem.strip()[:120]
    except ValueError as exc:
        await client.send_message(
            chat_id, f"⚠️ {safe_html(str(exc), 200)}\nSend a valid name, or tap Use Default Name.",
            buttons=merge_keyboard("naming"),
        )
        return
    async with user_locks.setdefault(user_id, asyncio.Lock()):
        session = state.get_merge_session(user_id)
        if not session or session["state"] != "naming":
            return
        await start_merge_processing(client, user_id, stem, job_tasks)


async def start_merge_processing(client, user_id: int, stem: str, job_tasks: dict) -> None:
    session = state.get_merge_session(user_id)
    if not session:
        return
    count = state.count_merge_files(user_id)
    state.update_merge_session(user_id, state="processing", output_name=stem, error_text=None)
    running, waiting, limit = queue_snapshot()
    if running < limit and waiting == 0:
        queue_line = "▶️ Starting now"
    else:
        queue_line = f"⏳ Queue position <b>#{waiting + 1}</b> · {running} job(s) running"
    text = (
        "<b>⚙️ MERGE STARTED</b>\n━━━━━━━━━━━━━━━━━━\n"
        f"📄 Name: <code>{safe_html(stem + '.pdf', 120)}</code>\n"
        f"📄 PDFs: <b>{count:,}</b>\n"
        f"{queue_line}\n\n"
        "Joining pages in the order you sent them, then uploading one PDF…"
    )
    msg_id = await repost_status(client, int(session["chat_id"]), session.get("status_message_id"), text, merge_keyboard("processing"))
    state.update_merge_session(user_id, status_message_id=msg_id)

    task_key = f"merge_{user_id}"
    if task_key not in job_tasks or job_tasks[task_key].done():
        job_tasks[task_key] = asyncio.create_task(
            run_queued(task_key, lambda: process_merge(client, user_id, job_tasks))
        )


async def stop_merge_job(client, user_id: int, job_tasks: dict) -> None:
    task = job_tasks.get(f"merge_{user_id}")
    if task and not task.done():
        task.cancel()
    state.update_merge_session(user_id, state="collecting", error_text=None)
    session = state.get_merge_session(user_id)
    if not session:
        return
    text = (
        "<b>⏹ MERGE STOPPED</b>\n━━━━━━━━━━━━━━━━━━\n"
        f"📄 PDFs kept: <b>{state.count_merge_files(user_id):,}</b>\n\n"
        "Remove or add PDFs if needed, then tap <b>Name & Merge</b> again."
    )
    msg_id = await repost_status(client, int(session["chat_id"]), session.get("status_message_id"), text, merge_keyboard("collecting"))
    state.update_merge_session(user_id, status_message_id=msg_id)


async def process_merge(client, user_id: int, job_tasks: dict) -> None:
    """Merge collected PDFs, upload the result, then remove temporary files."""
    task_key = f"merge_{user_id}"
    try:
        session = state.get_merge_session(user_id)
        if not session:
            return
        folder = _session_folder(session)
        folder.mkdir(parents=True, exist_ok=True)
        files = state.list_merge_files(user_id)
        if not files:
            raise ValueError("No PDFs remain in this merge.")
        file_count = len(files)
        total_pages = int(session.get("total_pages") or 0)
        output_path = Path(session.get("output_path") or (folder / "merged.pdf"))
        state.update_merge_session(user_id, output_path=str(output_path))

        # Reuse a previously completed output on retry (for example, if Telegram upload failed).
        if not output_path.is_file() or output_path.stat().st_size == 0:
            # Fail fast: merged output ≈ combined input size, so refuse before
            # doing heavy merge work that could never produce a valid result.
            combined = int(session.get("total_input_bytes") or 0)
            if combined > MAX_OUTPUT_SIZE_BYTES:
                raise ValueError(
                    f"Combined PDF size is {human_size(combined)} — the merged output would exceed the "
                    f"{human_size(MAX_OUTPUT_SIZE_BYTES)} limit. Remove some PDFs (↩️ Remove Last PDF) and retry."
                )
            await edit_message_safe(
                client, int(session["chat_id"]), session.get("status_message_id"),
                "<b>⚙️ MERGING PDFs</b>\n━━━━━━━━━━━━━━━━━━\n"
                f"📄 Joining <b>{file_count:,}</b> PDFs ({total_pages:,} pages) in send order…",
                merge_keyboard("processing"),
            )
            try:
                await client.send_chat_action(int(session["chat_id"]), "typing")
            except Exception:
                pass
            paths = [row["path"] for row in files]
            total_pages = await asyncio.to_thread(merge_pdfs, paths, output_path)

        if not output_path.is_file():
            raise RuntimeError("The merged PDF was not created.")
        output_size = output_path.stat().st_size
        if output_size > MAX_OUTPUT_SIZE_BYTES:
            raise ValueError(
                f"The merged PDF is {human_size(output_size)}, above the configured Telegram output limit "
                f"({human_size(MAX_OUTPUT_SIZE_BYTES)}). Remove some PDFs and retry."
            )

        # Send with a friendly filename: Merged-{n}-PDFs.pdf
        send_stem = session.get("output_name") or default_merge_stem(file_count)
        send_path = folder / f"{send_stem}.pdf"
        if send_path != output_path:
            os.replace(output_path, send_path)
            output_path = send_path
            state.update_merge_session(user_id, output_path=str(output_path))

        progress = UploadProgress(
            client, int(session["chat_id"]), session.get("status_message_id"),
            "UPLOADING MERGED PDF TO TELEGRAM",
            f"📄 <b>{file_count:,}</b> PDFs · 📑 <b>{total_pages:,}</b> pages",
            merge_keyboard("processing"),
        )
        await progress.show(0, output_size, immediate=True)

        await send_file_fast(
            client, int(session["chat_id"]),
            output_path,
            caption=(
                "✅ <b>PDFs MERGED SUCCESSFULLY</b>\n"
                f"📄 Source PDFs: <b>{file_count:,}</b>\n"
                f"📑 Pages: <b>{total_pages:,}</b>\n"
                f"📦 Size: <b>{human_size(output_size)}</b>\n"
                "🔢 Order: as you sent them"
            ),
            force_document=True,
            part_size_kb=512,
            progress_callback=progress.feed,
        )
        await progress.close()

        state.record_merge_success(user_id, total_pages)
        shutil.rmtree(folder, ignore_errors=True)
        state.delete_merge_session(user_id)
        await edit_message_safe(
            client,
            int(session["chat_id"]),
            session.get("status_message_id"),
            "<b>✅ MERGED PDF SENT SUCCESSFULLY</b>\n━━━━━━━━━━━━━━━━━━\n"
            f"📄 PDFs merged: <b>{file_count:,}</b>\n"
            f"📑 Pages created: <b>{total_pages:,}</b>\n"
            f"📦 PDF size: <b>{human_size(output_size)}</b>\n\n"
            "Your merged PDF is in the chat above. Temporary files have been cleaned up.",
            [[Button.inline("🔀 Merge More PDFs", b"merge:start"), Button.inline("🏠 Home", b"menu:home")]],
        )
    except asyncio.CancelledError:
        # Stopped by the user: drop the partial merged output; stop_merge_job restores collecting.
        session = state.get_merge_session(user_id)
        if session and session.get("output_path"):
            Path(session["output_path"]).unlink(missing_ok=True)
        raise
    except Exception as exc:
        log.exception("Merge failed for user %s", user_id)
        session = state.get_merge_session(user_id)
        if session:
            error = str(exc)[:800]
            state.update_merge_session(user_id, state="failed", error_text=error)
            fresh = state.get_merge_session(user_id) or session
            await edit_message_safe(
                client, int(session["chat_id"]), session.get("status_message_id"),
                merge_dashboard_text(fresh, state.count_merge_files(user_id),
                                     int(fresh.get("total_input_bytes") or 0),
                                     int(fresh.get("total_pages") or 0)),
                merge_keyboard("failed"),
            )
    finally:
        current = asyncio.current_task()
        if job_tasks.get(task_key) is current:
            job_tasks.pop(task_key, None)


async def cancel_merge(client, user_id: int, chat_id: int, notify: bool = True) -> bool:
    session = state.get_merge_session(user_id)
    if not session or session["state"] not in {"collecting", "failed", "naming"}:
        return False
    shutil.rmtree(_session_folder(session), ignore_errors=True)
    state.delete_merge_session(user_id)
    if notify:
        await client.send_message(chat_id, "✅ Merge cancelled. Temporary PDFs removed.")
    return True
