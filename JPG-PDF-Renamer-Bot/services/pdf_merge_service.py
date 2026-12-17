"""PDF merge service used by the PDF Tools Suite (Merge PDFs tool).

Merging is done with pypdf, a pure-Python PDF library, so no system tools or
external binaries are needed. PDFs are validated on download (magic bytes plus
a real page count) so corrupt or encrypted files are rejected before merging.
"""
from __future__ import annotations

import os
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError

_PDF_MAGIC = b"%PDF-"


def validate_pdf_file(path: str | Path) -> tuple[bool, int, str | None]:
    """Check a downloaded file is a readable PDF; return (ok, page_count, error)."""
    file_path = Path(path)
    try:
        with file_path.open("rb") as handle:
            header = handle.read(5)
        if header != _PDF_MAGIC:
            return False, 0, "File does not start with the PDF signature (%PDF-)."
        reader = PdfReader(str(file_path), strict=False)
        if reader.is_encrypted:
            return False, 0, "Password-protected PDFs cannot be merged. Send an unlocked copy."
        pages = len(reader.pages)
        if pages <= 0:
            return False, 0, "The PDF has no readable pages."
        return True, pages, None
    except (PdfReadError, ValueError, OSError) as exc:
        return False, 0, f"Could not read this PDF: {str(exc)[:160]}"


def pdf_page_count(path: str | Path) -> int:
    """Return the page count of a previously validated PDF."""
    reader = PdfReader(str(path), strict=False)
    return len(reader.pages)


def merge_pdfs(pdf_paths: list[str | Path], output_path: str | Path) -> int:
    """Merge PDFs in the given order into one PDF; return the total page count.

    Pages keep their original sizes and content. Bookmarks from each source
    PDF are preserved by pypdf's append operation.
    """
    if not pdf_paths:
        raise ValueError("No PDFs were supplied for merging.")

    sources = [Path(path) for path in pdf_paths]
    for index, source in enumerate(sources, start=1):
        if not source.is_file():
            raise FileNotFoundError(f"PDF {index} is missing: {source.name}")

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary_output = output.with_suffix(".building.pdf")

    writer = PdfWriter()
    total_pages = 0
    try:
        for index, source in enumerate(sources, start=1):
            try:
                writer.append(str(source))
            except (PdfReadError, ValueError, OSError) as exc:
                raise ValueError(f"Could not merge PDF {index} ({source.name}): {exc}") from exc
        total_pages = len(writer.pages)
        if total_pages <= 0:
            raise ValueError("The merged PDF would have no pages.")
        with temporary_output.open("wb") as handle:
            writer.write(handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_output, output)
    finally:
        if temporary_output.exists():
            temporary_output.unlink(missing_ok=True)
    return total_pages
