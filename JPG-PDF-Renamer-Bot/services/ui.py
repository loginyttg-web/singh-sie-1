"""User-facing bot copy and status-message helpers."""
from __future__ import annotations

import html
import logging
from pathlib import Path

from keyboards.menus import home_keyboard, pdf_job_keyboard

log = logging.getLogger(__name__)


def human_size(size: int | float) -> str:
    value = max(0, float(size))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{value:.1f} TB"


def home_text(first_name: str | None = None) -> str:
    name = html.escape((first_name or "there").strip()[:60])
    return (
        "<b>🧰 FILE TOOLS BOT</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"Hello, <b>{name}</b>!\n\n"
        "📸 <b>JPG → PDF</b>\n"
        "Collect 500+ photos in batches and combine them into one PDF.\n\n"
        "🔀 <b>Merge PDFs</b>\n"
        "Send multiple PDFs and combine them into a single PDF, in the order you send them.\n\n"
        "✏️ <b>File Renamer</b>\n"
        "Rename PDFs, documents, ZIPs, videos and other files without changing their contents.\n\n"
        "Choose a tool below to get started."
    )


def help_text() -> str:
    return (
        "<b>ℹ️ HOW TO USE</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "<b>📸 JPG → PDF</b>\n"
        "1. Tap <b>JPG → PDF</b>.\n"
        "2. Send or forward photos to the bot in batches.\n"
        "3. The counter updates as photos arrive.\n"
        "4. Tap <b>Finish & Create PDF</b> after the last batch.\n\n"
        "Photo pages are sorted by Telegram message order. JPG, PNG, WEBP, GIF, BMP and other common image formats are supported.\n\n"
        "<b>🔀 Merge PDFs</b>\n"
        "1. Tap <b>Merge PDFs</b>.\n"
        "2. Send the PDF files one by one (or forward them in batches). The bot validates each PDF and counts its pages.\n"
        "3. Tap <b>Merge & Send</b> after the last PDF. Pages are joined in the order you sent them.\n\n"
        "Password-protected PDFs cannot be merged — send an unlocked copy. Use <b>Remove Last PDF</b> to fix the order.\n\n"
        "<b>✏️ File Renamer</b>\n"
        "1. Tap <b>Rename File</b>.\n"
        "2. Send the file.\n"
        "3. Type its new name and confirm. The original extension is preserved.\n\n"
        "Use <code>/cancel</code> to cancel a rename prompt or merge. The bot processes jobs in your private chat only."
    )


def pdf_dashboard_text(job: dict, photo_count: int, input_bytes: int) -> str:
    job_id = int(job["job_id"])
    status = job["status"]
    if status == "collecting":
        batch_equivalents = (photo_count + 99) // 100
        return (
            "<b>📸 JPG → PDF · ACTIVE JOB</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"🆔 Job: <code>PDF-{job_id:04d}</code>\n"
            f"✅ Photos collected: <b>{photo_count:,}</b>\n"
            f"📦 Input size: <b>{human_size(input_bytes)}</b>\n"
            f"🗂️ Batch equivalents: <b>{batch_equivalents:,} × 100 photos</b>\n"
            "📄 Output: <b>One PDF · A4 pages</b>\n\n"
            "🟢 Collection is open; you can keep adding batches.\n"
            "Tap <b>Finish & Create PDF</b> only after the final batch."
        )
    if status == "processing":
        return (
            "<b>⚙️ CREATING YOUR PDF</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"🆔 Job: <code>PDF-{job_id:04d}</code>\n"
            f"🖼️ Pages: <b>{int(job.get('total_images') or photo_count):,}</b>\n"
            "📄 Building a single ordered PDF, then uploading it to Telegram.\n\n"
            "Please keep this chat open. Upload progress will appear here."
        )
    if status == "failed":
        error = html.escape((job.get("error_text") or "The PDF could not be completed.")[:600])
        return (
            "<b>⚠️ PDF JOB NEEDS ATTENTION</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"🆔 Job: <code>PDF-{job_id:04d}</code>\n"
            f"🖼️ Photos collected: <b>{int(job.get('total_images') or photo_count):,}</b>\n\n"
            f"<b>Reason:</b> {error}\n\n"
            "You can retry, remove the last photo, or cancel this job."
        )
    return (
        "<b>📸 JPG → PDF</b>\n"
        f"Job <code>PDF-{job_id:04d}</code> is currently <b>{html.escape(status)}</b>."
    )


def merge_dashboard_text(session: dict, file_count: int, input_bytes: int, total_pages: int) -> str:
    status = session["state"]
    if status == "collecting":
        return (
            "<b>🔀 MERGE PDFs · ACTIVE</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"📄 PDFs collected: <b>{file_count:,}</b>\n"
            f"📑 Total pages: <b>{total_pages:,}</b>\n"
            f"📦 Input size: <b>{human_size(input_bytes)}</b>\n"
            "📄 Output: <b>One merged PDF</b>\n\n"
            "🟢 Collection is open; send more PDFs to add them.\n"
            "Pages are joined in the order you send them. Tap <b>Merge & Send</b> only after the last PDF."
        )
    if status == "processing":
        return (
            "<b>⚙️ MERGING YOUR PDFs</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"📄 PDFs: <b>{file_count:,}</b>\n"
            f"📑 Pages: <b>{total_pages:,}</b>\n"
            "📄 Joining all pages into one PDF, then uploading it to Telegram.\n\n"
            "Please keep this chat open. Upload progress will appear here."
        )
    if status == "failed":
        error = html.escape((session.get("error_text") or "The merge could not be completed.")[:600])
        return (
            "<b>⚠️ MERGE NEEDS ATTENTION</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"📄 PDFs collected: <b>{file_count:,}</b>\n"
            f"📑 Total pages: <b>{total_pages:,}</b>\n\n"
            f"<b>Reason:</b> {error}\n\n"
            "You can retry, remove the last PDF, or cancel this merge."
        )
    return (
        "<b>🔀 Merge PDFs</b>\n"
        f"This merge is currently <b>{html.escape(status)}</b>."
    )


def _progress_bar(done: int, total: int, width: int = 12) -> str:
    ratio = 0 if total <= 0 else min(1.0, max(0.0, done / total))
    full = int(round(ratio * width))
    return f"<code>{'█' * full}{'░' * (width - full)}</code>"


async def edit_message_safe(client, chat_id: int, message_id: int | None, text: str, buttons=None) -> bool:
    if not message_id:
        return False
    try:
        await client.edit_message(chat_id, message_id, text, buttons=buttons, link_preview=False)
        return True
    except Exception as exc:
        log.debug("Could not edit status message %s: %s", message_id, exc)
        return False


async def show_home(client, chat_id: int, user_id: int, first_name: str | None, edit_message_id: int | None = None, admin_ids=frozenset()):
    buttons = home_keyboard(user_id in admin_ids)
    text = home_text(first_name)
    if edit_message_id and await edit_message_safe(client, chat_id, edit_message_id, text, buttons):
        return edit_message_id
    message = await client.send_message(chat_id, text, buttons=buttons, link_preview=False)
    return message.id
