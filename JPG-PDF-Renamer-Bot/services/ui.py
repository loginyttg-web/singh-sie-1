"""User-facing bot copy and status-message helpers."""
from __future__ import annotations

import asyncio
import html
import logging
import time
from pathlib import Path
from typing import Any

from config import MAX_IMAGES_PER_PDF, MAX_PDFS_PER_MERGE
from services import file_state as state
from services.job_queue import queue_snapshot
from keyboards.menus import home_keyboard

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Small formatting helpers
# ---------------------------------------------------------------------------


def human_size(size: int | float) -> str:
    value = max(0, float(size))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{value:.1f} TB"


def percent_of(done: int | float, total: int | float) -> int:
    if total <= 0:
        return 0
    return min(100, max(0, int(done * 100 / total)))


def progress_bar(done: int | float, total: int | float, width: int = 20) -> str:
    ratio = 0.0 if total <= 0 else min(1.0, max(0.0, done / total))
    full = int(round(ratio * width))
    return f"<code>{'█' * full}{'░' * (width - full)}</code>"


def safe_html(value: str, limit: int = 80) -> str:
    return html.escape(str(value)[:limit])


async def answer_callback(event, text: str | None = None, *, alert: bool = False) -> None:
    """Acknowledge a button press instantly so the Telegram spinner never hangs.

    Safe to call more than once; later calls are ignored by Telegram and any
    error is swallowed, so this is always safe to await first in a branch.
    """
    try:
        await event.answer(text, alert=alert)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Fast, coalesced status-message editing
# ---------------------------------------------------------------------------
# During photo/PDF collection and uploads the status message changes dozens of
# times per minute. Raw edits flood Telegram and make the whole bot feel slow,
# so updates are coalesced: at most one edit every _MIN_INTERVAL seconds per
# message, always ending on the latest text (trailing edge).

_MIN_INTERVAL = 0.9
_LAST_TEXT: dict[tuple[int, int], str] = {}
_BUTTONS_SIG: dict[tuple[int, int], tuple] = {}
_EDITORS: dict[tuple[int, int], "DebouncedEditor"] = {}


def _buttons_sig(buttons: Any) -> tuple:
    if not buttons:
        return ()
    rows = buttons if isinstance(buttons, (list, tuple)) else [buttons]
    flat: list[tuple[str, bytes]] = []
    for row in rows:
        items = row if isinstance(row, (list, tuple)) else [row]
        for button in items:
            flat.append((str(getattr(button, "text", "")), bytes(getattr(button, "data", b"") or b"")))
    return tuple(flat)


def _signature(text: str, buttons: Any) -> tuple[str, tuple]:
    return (text, _buttons_sig(buttons))


class DebouncedEditor:
    """Coalesces rapid updates of one Telegram message into cheap edits."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._pending: tuple[str, Any] | None = None
        self._task: asyncio.Task | None = None

    async def submit(self, client, chat_id: int, message_id: int, text: str,
                     buttons: Any = None, *, immediate: bool = False,
                     delay: float = _MIN_INTERVAL) -> bool:
        async with self._lock:
            self._pending = (text, buttons)
            if immediate:
                self._cancel_task()
                return await self._flush(client, chat_id, message_id)
            if self._task is None or self._task.done():
                self._task = asyncio.create_task(self._delayed(client, chat_id, message_id, delay))
        return False

    def cancel(self) -> None:
        self._cancel_task()
        self._pending = None

    def _cancel_task(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None

    async def _delayed(self, client, chat_id: int, message_id: int, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        async with self._lock:
            if self._task is asyncio.current_task():
                self._task = None
            await self._flush(client, chat_id, message_id)

    async def _flush(self, client, chat_id: int, message_id: int) -> bool:
        if self._pending is None:
            return False
        text, buttons = self._pending
        self._pending = None
        return await edit_message_safe(client, chat_id, message_id, text, buttons)


async def debounced_edit(client, chat_id: int, message_id: int | None, text: str,
                         buttons: Any = None, *, immediate: bool = False,
                         delay: float = _MIN_INTERVAL) -> bool:
    """Update a status message, coalescing rapid successive calls."""
    if not message_id:
        return False
    key = (int(chat_id), int(message_id))
    editor = _EDITORS.get(key)
    if editor is None:
        editor = DebouncedEditor()
        _EDITORS[key] = editor
        if len(_EDITORS) > 512:  # keep the registry bounded
            for old_key in list(_EDITORS)[:128]:
                old_editor = _EDITORS.pop(old_key, None)
                if old_editor is not None:
                    old_editor.cancel()
    return await editor.submit(client, int(chat_id), int(message_id), text, buttons,
                               immediate=immediate, delay=delay)


# ---------------------------------------------------------------------------
# Message editing
# ---------------------------------------------------------------------------


async def edit_message_safe(client, chat_id: int, message_id: int | None, text: str, buttons=None) -> bool:
    """Edit a status message; never raises. Skips no-op edits for speed."""
    if not message_id:
        return False
    key = (int(chat_id), int(message_id))
    # A plain edit supersedes anything a debounce timer still wanted to send.
    editor = _EDITORS.get(key)
    if editor is not None:
        editor.cancel()
    if _LAST_TEXT.get(key) == text and _BUTTONS_SIG.get(key) == _buttons_sig(buttons):
        return True
    try:
        await client.edit_message(chat_id, message_id, text, buttons=buttons, link_preview=False)
        _LAST_TEXT[key] = text
        _BUTTONS_SIG[key] = _buttons_sig(buttons)
        return True
    except Exception as exc:
        log.debug("Could not edit status message %s: %s", message_id, exc)
        return False


async def show_home(client, chat_id: int, user_id: int, first_name: str | None, edit_message_id: int | None = None, admin_ids=frozenset()):
    buttons = home_keyboard(user_id in admin_ids)
    text = home_text(first_name, user_id)
    if edit_message_id and await edit_message_safe(client, chat_id, edit_message_id, text, buttons):
        return edit_message_id
    message = await client.send_message(chat_id, text, buttons=buttons, link_preview=False)
    return message.id


# ---------------------------------------------------------------------------
# Copy: home, help
# ---------------------------------------------------------------------------


_JOB_LABELS = {
    "collecting": "collecting photos",
    "naming": "waiting for a file name",
    "processing": "building PDF",
    "failed": "failed · retry available",
}


def active_status_block(user_id: int | None) -> str:
    """Short live summary of this user's running work and the shared queue."""
    if not user_id:
        return ""
    lines = []
    job = state.get_active_job(int(user_id))
    if job:
        label = _JOB_LABELS.get(job["status"], job["status"])
        lines.append(f"📸 PDF-{int(job['job_id']):04d} · <b>{label}</b>")
    merge = state.get_merge_session(int(user_id))
    if merge and merge.get("state") in {"collecting", "naming", "processing", "failed"}:
        label = {"collecting": "collecting PDFs", "naming": "waiting for a file name",
                 "processing": "merging", "failed": "failed · retry available"}[merge["state"]]
        lines.append(f"🔀 Merge · <b>{label}</b>")
    if not lines:
        return ""
    running, waiting, limit = queue_snapshot()
    lines.append(f"⚙️ Server: {running}/{limit} busy · {waiting} waiting")
    return "━━ <b>YOUR ACTIVE WORK</b> ━━\n" + "\n".join(lines) + "\n\n"


def home_text(first_name: str | None = None, user_id: int | None = None) -> str:
    name = html.escape((first_name or "there").strip()[:60])
    return (
        "<b>🧰 FILE TOOLS BOT</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"Hello, <b>{name}</b>! Pick a tool below 👇\n\n"
        + active_status_block(user_id) +
        "📸 <b>JPG → PDF</b>\n"
        "Send photos in batches → get one ordered PDF.\n\n"
        "🔀 <b>Merge PDFs</b>\n"
        "Send PDFs one by one → get one combined PDF.\n\n"
        "✏️ <b>File Renamer</b>\n"
        "Send any file → type a new name → get the renamed copy.\n\n"
        "💡 /help for steps · /cancel to stop any flow · /myusage for your stats"
    )


def help_text() -> str:
    return (
        "<b>ℹ️ HOW TO USE</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "<b>📸 JPG → PDF</b>\n"
        "1. Tap <b>JPG → PDF</b>.\n"
        "2. Send or forward photos in batches.\n"
        "3. Watch the live counter update as photos arrive.\n"
        "4. Tap <b>✅ Finish & Create PDF</b> after the last batch.\n\n"
        "Pages are sorted by Telegram message order. JPG, PNG, WEBP, GIF, BMP and TIFF are supported.\n\n"
        "<b>🔀 Merge PDFs</b>\n"
        "1. Tap <b>Merge PDFs</b>.\n"
        "2. Send the PDF files one by one (or forward batches). Each PDF is validated and its pages counted.\n"
        "3. Tap <b>✅ Merge & Send</b> after the last PDF — pages join in send order.\n\n"
        "Password-protected PDFs cannot be merged — send an unlocked copy. <b>↩️ Remove Last PDF</b> fixes the order.\n\n"
        "<b>✏️ File Renamer</b>\n"
        "1. Tap <b>Rename File</b>.\n"
        "2. Send the file.\n"
        "3. Type the new name and confirm. The original extension is preserved.\n\n"
        "The bot works in private chats only. Type /cancel to stop any running flow."
    )


# ---------------------------------------------------------------------------
# Copy: dashboards
# ---------------------------------------------------------------------------


def pdf_dashboard_text(job: dict, photo_count: int, input_bytes: int) -> str:
    job_id = int(job["job_id"])
    status = job["status"]
    if status == "collecting":
        batch_equivalents = (photo_count + 99) // 100
        return (
            "<b>📸 JPG → PDF · COLLECTING</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"🆔 Job: <code>PDF-{job_id:04d}</code>\n"
            f"🖼️ Photos: <b>{photo_count:,}</b> / {MAX_IMAGES_PER_PDF:,}\n"
            f"{progress_bar(photo_count, MAX_IMAGES_PER_PDF, 15)}\n"
            f"📦 Input size: <b>{human_size(input_bytes)}</b>\n"
            f"🗂️ Batches of 100: <b>{batch_equivalents:,}</b>\n"
            "📄 Output: <b>one PDF · A4 pages · message order</b>\n\n"
            "🟢 <b>Collection is open</b> — keep sending or forwarding photos.\n"
            "Tap <b>✅ Finish & Create PDF</b> only after the final batch."
        )
    if status == "processing":
        return (
            "<b>⚙️ CREATING YOUR PDF</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"🆔 Job: <code>PDF-{job_id:04d}</code>\n"
            f"🖼️ Pages: <b>{int(job.get('total_images') or photo_count):,}</b>\n"
            "📄 Building one ordered PDF, then uploading it here.\n\n"
            "Sit tight — upload progress appears below ⬇️"
        )
    if status == "failed":
        error = html.escape((job.get("error_text") or "The PDF could not be completed.")[:600])
        return (
            "<b>⚠️ PDF JOB NEEDS ATTENTION</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"🆔 Job: <code>PDF-{job_id:04d}</code>\n"
            f"🖼️ Photos safe: <b>{int(job.get('total_images') or photo_count):,}</b>\n\n"
            f"<b>Reason:</b> {error}\n\n"
            "Your photos are kept. <b>🔁 Retry</b> to try again, or remove the last photo / cancel."
        )
    return (
        "<b>📸 JPG → PDF</b>\n"
        f"Job <code>PDF-{job_id:04d}</code> is currently <b>{html.escape(status)}</b>."
    )


def merge_dashboard_text(session: dict, file_count: int, input_bytes: int, total_pages: int,
                         last_added: str | None = None) -> str:
    status = session["state"]
    if status == "collecting":
        last_line = f"➕ Last added: <code>{safe_html(last_added, 60)}</code>\n" if last_added else ""
        return (
            "<b>🔀 MERGE PDFs · COLLECTING</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"📄 PDFs: <b>{file_count:,}</b> / {MAX_PDFS_PER_MERGE:,}\n"
            f"{progress_bar(file_count, MAX_PDFS_PER_MERGE, 15)}\n"
            f"📑 Total pages: <b>{total_pages:,}</b>\n"
            f"📦 Input size: <b>{human_size(input_bytes)}</b>\n"
            f"{last_line}"
            "📄 Output: <b>one merged PDF · send order</b>\n\n"
            "🟢 <b>Collection is open</b> — send more PDFs to add them.\n"
            "Tap <b>✅ Merge & Send</b> only after the last PDF."
        )
    if status == "processing":
        return (
            "<b>⚙️ MERGING YOUR PDFs</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"📄 PDFs: <b>{file_count:,}</b>\n"
            f"📑 Pages: <b>{total_pages:,}</b>\n"
            "📄 Joining every page in send order, then uploading the result here.\n\n"
            "Sit tight — upload progress appears below ⬇️"
        )
    if status == "failed":
        error = html.escape((session.get("error_text") or "The merge could not be completed.")[:600])
        return (
            "<b>⚠️ MERGE NEEDS ATTENTION</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"📄 PDFs safe: <b>{file_count:,}</b>\n"
            f"📑 Pages: <b>{total_pages:,}</b>\n\n"
            f"<b>Reason:</b> {error}\n\n"
            "Your PDFs are kept. <b>🔁 Retry Merge</b> to try again, or remove the last PDF / cancel."
        )
    return (
        "<b>🔀 Merge PDFs</b>\n"
        f"This merge is currently <b>{html.escape(status)}</b>."
    )


# ---------------------------------------------------------------------------
# Copy: shared upload progress card + throttled publisher
# ---------------------------------------------------------------------------


def _duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes}m {seconds}s" if minutes < 60 else f"{minutes // 60}h {minutes % 60}m"


def upload_progress_text(title: str, subtitle: str, current: int, total: int,
                         speed_bytes_per_second: float = 0, eta_seconds: float | None = None) -> str:
    percent = percent_of(current, total)
    downloading = title.upper().startswith("DOWNLOADING")
    icon = "📥" if downloading else "📤"
    verb = "Downloaded" if downloading else "Uploaded"
    speed_line = "⏱️ Estimating speed…"
    if speed_bytes_per_second > 0:
        speed_line = f"⚡ Speed: <b>{human_size(speed_bytes_per_second)}/s</b>"
        if eta_seconds is not None:
            speed_line += f" · ⏳ ETA: <b>{_duration(eta_seconds)}</b>"
    return (
        f"<b>{icon} {html.escape(title)}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"{subtitle}\n"
        f"📦 Size: <b>{human_size(total)}</b>\n"
        f"{icon} {verb}: <b>{percent}%</b> · <b>{human_size(current)}</b> / <b>{human_size(total)}</b>\n"
        f"{speed_line}\n"
        f"{progress_bar(current, total, 20)}"
    )


class UploadProgress:
    """Throttled upload-progress publisher bound to one status message.

    Feed it with the synchronous ``progress_callback`` of Telethon; it coalesces
    updates so a 500 MB upload produces a handful of edits instead of hundreds,
    and always finishes on a 100% frame.
    """

    def __init__(self, client, chat_id: int, message_id: int | None, title: str,
                 subtitle: str, buttons: Any = None, delay: float = 0.9) -> None:
        self._client = client
        self._chat_id = int(chat_id)
        self._message_id = message_id
        self._title = title
        self._subtitle = subtitle
        self._buttons = buttons
        self._delay = delay
        self._started_at = time.monotonic()
        self._tasks: list[asyncio.Task] = []

    async def show(self, current: int, total: int, *, immediate: bool = False) -> None:
        elapsed = max(0.25, time.monotonic() - self._started_at)
        speed = current / elapsed
        eta = max(0, total - current) / speed if speed > 0 else None
        text = upload_progress_text(self._title, self._subtitle, current, total, speed, eta)
        await debounced_edit(self._client, self._chat_id, self._message_id, text,
                             self._buttons, immediate=immediate, delay=self._delay)

    def feed(self, current: int, total: int) -> None:
        """Telethon progress_callback entry point (sync)."""
        done = current >= total
        self._tasks.append(asyncio.create_task(self.show(current, total, immediate=done)))

    async def close(self) -> None:
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)


async def repost_status(client, chat_id: int, old_message_id: int | None, text: str, buttons=None) -> int:
    """Send a fresh status message at the bottom of the chat and remove the previous one.

    Editing an old message never moves it below newer messages, so progress is
    reposted as a new message the user actually sees. Returns the new message id.
    """
    message = await client.send_message(chat_id, text, buttons=buttons, link_preview=False)
    if old_message_id:
        try:
            await client.delete_messages(chat_id, [int(old_message_id)])
        except Exception:
            pass
    return int(message.id)
