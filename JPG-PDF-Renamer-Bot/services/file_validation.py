"""File detection, safe filenames, and size checks."""
from __future__ import annotations

import mimetypes
import re
from pathlib import Path
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from telethon.tl.custom.message import Message

from PIL import Image, UnidentifiedImageError
IMAGE_MIME_ALLOWLIST = {
    "image/jpeg", "image/jpg", "image/png", "image/webp", "image/tiff",
    "image/bmp", "image/gif",
}
SAFE_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp", ".gif"}


def message_file_info(message: Any) -> dict[str, Any] | None:
    """Return basic file metadata for a Telegram message with downloadable media."""
    file_obj = getattr(message, "file", None)
    if not file_obj:
        return None
    original_name = getattr(file_obj, "name", None) or ""
    mime_type = getattr(file_obj, "mime_type", None) or "application/octet-stream"
    size = int(getattr(file_obj, "size", 0) or 0)
    is_photo = bool(getattr(message, "photo", None))
    if not original_name:
        ext = mimetypes.guess_extension(mime_type) or (".jpg" if is_photo else "")
        if ext == ".jpe":
            ext = ".jpg"
        original_name = f"telegram_file_{message.id}{ext}"
    ext = Path(original_name).suffix.lower()
    if is_photo and not ext:
        ext = ".jpg"
        original_name += ext
    return {
        "original_name": original_name,
        "mime_type": mime_type.lower(),
        "size_bytes": size,
        "is_photo": is_photo,
        "extension": ext,
    }


def is_supported_image(info: dict[str, Any] | None) -> bool:
    if not info:
        return False
    mime_type = str(info["mime_type"]).lower()
    extension = str(info["extension"]).lower()
    return mime_type in IMAGE_MIME_ALLOWLIST or (mime_type.startswith("image/") and extension in SAFE_IMAGE_EXTENSIONS)


def is_pdf_file(info: dict[str, Any] | None) -> bool:
    """True when a Telegram file looks like a PDF (extension or MIME type)."""
    if not info:
        return False
    mime_type = str(info["mime_type"]).lower()
    extension = str(info["extension"]).lower()
    return mime_type == "application/pdf" or extension == ".pdf"


def validate_image_file(path: str | Path) -> tuple[bool, str | None]:
    try:
        with Image.open(path) as image:
            image.verify()
        return True, None
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        return False, str(exc)[:160]


def safe_new_filename(user_input: str, original_name: str) -> str:
    """Sanitize requested name and preserve the original extension."""
    raw = (user_input or "").strip().replace("\\", "/")
    name = raw.rsplit("/", 1)[-1]
    # Remove control chars and filesystem-sensitive punctuation, but keep unicode.
    name = re.sub(r"[\x00-\x1f\x7f]", "", name)
    name = re.sub(r'[<>:"|?*]', "_", name).strip(" .")
    if not name or name in {".", ".."}:
        raise ValueError("Filename empty hai. Koi valid naam bhejo.")

    original_ext = Path(original_name).suffix
    supplied_ext = Path(name).suffix
    if original_ext:
        if supplied_ext:
            stem = name[: -len(supplied_ext)]
        else:
            stem = name
        stem = stem.strip(" .")
        if not stem:
            raise ValueError("Filename ka main naam blank nahi ho sakta.")
        name = stem + original_ext
    elif supplied_ext:
        # Files without extension can keep a user-supplied extension.
        name = name

    if len(name) > 180:
        suffix = Path(name).suffix
        stem = name[: max(1, 180 - len(suffix))]
        name = stem + suffix
    return name
