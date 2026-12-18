"""Memory-conscious A4 image-to-PDF conversion using Pillow only.

Images are normalised one at a time and embedded as JPEG streams. This avoids
holding hundreds of full-resolution images in memory and does not need an
external PDF library or database.
"""
from __future__ import annotations

import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from PIL import Image, ImageOps, UnidentifiedImageError

_A4_PORTRAIT = (595.2756, 841.8898)  # PDF points
_A4_LANDSCAPE = (841.8898, 595.2756)


def _normalise_image(source: Path, destination: Path) -> tuple[Path, int, int]:
    """Rotate from EXIF, flatten transparency on white, and write an RGB JPEG."""
    with Image.open(source) as opened:
        # Fast path: plain RGB JPEGs with no EXIF rotation are embedded as-is
        # (no decode/re-encode), which is the common case for phone photos.
        if (
            opened.format == "JPEG"
            and opened.mode == "RGB"
            and opened.getexif().get(0x0112, 1) in (0, 1)
        ):
            width, height = opened.size
            if width > 0 and height > 0:
                # Keep the original JPEG stream: it is already PDF-embeddable.
                # Avoiding a second full-file copy saves both conversion time and disk I/O.
                return source, width, height
        opened.seek(0)  # Animated formats use their first frame.
        image = ImageOps.exif_transpose(opened.copy())
        if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
            rgba = image.convert("RGBA")
            background = Image.new("RGB", rgba.size, "white")
            background.paste(rgba, mask=rgba.getchannel("A"))
            image = background
        else:
            image = image.convert("RGB")
        width, height = image.size
        if width <= 0 or height <= 0:
            raise ValueError(f"Image has invalid dimensions: {source.name}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        image.save(destination, format="JPEG", quality=92, optimize=False, progressive=False)
    return destination, width, height


def _pdf_object(handle, object_id: int, body: bytes, offsets: list[int]) -> None:
    offsets[object_id] = handle.tell()
    handle.write(f"{object_id} 0 obj\n".encode("ascii"))
    handle.write(body)
    handle.write(b"\nendobj\n")


def _page_content(image_width: int, image_height: int, page_width: float, page_height: float) -> bytes:
    scale = min(page_width / image_width, page_height / image_height)
    draw_width = image_width * scale
    draw_height = image_height * scale
    x = (page_width - draw_width) / 2
    y = (page_height - draw_height) / 2
    return (
        f"q\n{draw_width:.4f} 0 0 {draw_height:.4f} {x:.4f} {y:.4f} cm\n/Im0 Do\nQ\n"
    ).encode("ascii")


def create_pdf(image_paths: list[str | Path], output_path: str | Path, a4: bool = True) -> Path:
    """Create one PDF in the supplied order, processing at most one image in RAM."""
    if not image_paths:
        raise ValueError("No images were supplied for PDF conversion.")

    sources = [Path(path) for path in image_paths]
    for index, source in enumerate(sources, start=1):
        if not source.is_file():
            raise FileNotFoundError(f"Image {index} is missing: {source.name}")

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    normalised_dir = output.parent / "normalised"
    normalised_dir.mkdir(parents=True, exist_ok=True)

    def _prepare(item: tuple[int, Path]) -> tuple[Path, int, int]:
        index, source = item
        target = normalised_dir / f"page_{index:05d}.jpg"
        try:
            return _normalise_image(source, target)
        except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
            raise ValueError(f"Could not read image {index} ({source.name}): {exc}") from exc

    workers = max(1, min(4, os.cpu_count() or 1, len(sources)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        prepared = list(pool.map(_prepare, enumerate(sources, start=1)))  # keeps input order

    temporary_output = output.with_suffix(".building.pdf")
    object_count = 2 + len(prepared) * 3
    offsets = [0] * (object_count + 1)
    try:
        with temporary_output.open("wb") as handle:
            handle.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
            _pdf_object(handle, 1, b"<< /Type /Catalog /Pages 2 0 R >>", offsets)
            kids = " ".join(f"{3 + 3 * i} 0 R" for i in range(len(prepared)))
            _pdf_object(
                handle, 2,
                f"<< /Type /Pages /Kids [{kids}] /Count {len(prepared)} >>".encode("ascii"),
                offsets,
            )

            for index, (jpeg_path, image_width, image_height) in enumerate(prepared):
                page_object = 3 + 3 * index
                content_object = page_object + 1
                image_object = page_object + 2
                if a4:
                    page_width, page_height = _A4_LANDSCAPE if image_width > image_height else _A4_PORTRAIT
                else:
                    page_width, page_height = float(image_width), float(image_height)
                page_body = (
                    f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {page_width:.4f} {page_height:.4f}] "
                    f"/Resources << /XObject << /Im0 {image_object} 0 R >> >> "
                    f"/Contents {content_object} 0 R >>"
                ).encode("ascii")
                _pdf_object(handle, page_object, page_body, offsets)

                content = _page_content(image_width, image_height, page_width, page_height)
                content_body = f"<< /Length {len(content)} >>\nstream\n".encode("ascii") + content + b"endstream"
                _pdf_object(handle, content_object, content_body, offsets)

                jpeg_size = jpeg_path.stat().st_size
                offsets[image_object] = handle.tell()
                handle.write(f"{image_object} 0 obj\n".encode("ascii"))
                image_header = (
                    f"<< /Type /XObject /Subtype /Image /Width {image_width} /Height {image_height} "
                    f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode "
                    f"/Length {jpeg_size} >>\nstream\n"
                ).encode("ascii")
                handle.write(image_header)
                with jpeg_path.open("rb") as image_file:
                    shutil.copyfileobj(image_file, handle, length=1024 * 1024)
                handle.write(b"\nendstream\nendobj\n")

            xref_offset = handle.tell()
            handle.write(f"xref\n0 {object_count + 1}\n".encode("ascii"))
            handle.write(b"0000000000 65535 f \n")
            for object_id in range(1, object_count + 1):
                handle.write(f"{offsets[object_id]:010d} 00000 n \n".encode("ascii"))
            handle.write(
                f"trailer\n<< /Size {object_count + 1} /Root 1 0 R >>\n"
                f"startxref\n{xref_offset}\n%%EOF\n".encode("ascii")
            )
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_output, output)
    finally:
        if temporary_output.exists():
            temporary_output.unlink(missing_ok=True)
    return output
