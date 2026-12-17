import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("API_ID", "123456")
os.environ.setdefault("API_HASH", "test_api_hash")
os.environ.setdefault("BOT_TOKEN", "123456789:test_token")
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="filetools-test-data-"))

try:
    from pypdf import PdfReader, PdfWriter
    from services.pdf_merge_service import validate_pdf_file, merge_pdfs, pdf_page_count
    DEPS_AVAILABLE = True
except Exception:
    DEPS_AVAILABLE = False


def _make_pdf(path: Path, page_sizes: list[tuple[float, float]]) -> None:
    writer = PdfWriter()
    for width, height in page_sizes:
        writer.add_blank_page(width=width, height=height)
    with path.open("wb") as handle:
        writer.write(handle)


@unittest.skipUnless(DEPS_AVAILABLE, "pypdf dependency is not installed")
class PdfMergeServiceTests(unittest.TestCase):
    def test_validate_accepts_real_pdf_and_counts_pages(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ok.pdf"
            _make_pdf(path, [(200, 100), (200, 100), (200, 100)])
            valid, pages, error = validate_pdf_file(path)
            self.assertTrue(valid)
            self.assertEqual(pages, 3)
            self.assertIsNone(error)

    def test_validate_rejects_non_pdf_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fake.pdf"
            path.write_bytes(b"this is definitely not a pdf file")
            valid, pages, error = validate_pdf_file(path)
            self.assertFalse(valid)
            self.assertEqual(pages, 0)
            self.assertIn("PDF signature", error or "")

    def test_validate_rejects_corrupt_pdf(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "corrupt.pdf"
            path.write_bytes(b"%PDF-1.7\nthis header lies; no xref table follows")
            valid, pages, error = validate_pdf_file(path)
            self.assertFalse(valid)
            self.assertEqual(pages, 0)
            self.assertTrue(error)

    def test_merge_combines_in_given_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / "a.pdf"     # tall pages
            second = root / "b.pdf"    # wide pages
            third = root / "c.pdf"     # square pages
            _make_pdf(first, [(100, 300), (100, 300)])
            _make_pdf(second, [(400, 100)])
            _make_pdf(third, [(250, 250)])
            output = root / "merged.pdf"
            total = merge_pdfs([first, second, third], output)

            self.assertEqual(total, 4)
            self.assertTrue(output.exists())
            self.assertEqual(output.read_bytes()[:5], b"%PDF-")

            reader = PdfReader(str(output))
            sizes = [(float(p.mediabox.width), float(p.mediabox.height)) for p in reader.pages]
            self.assertEqual(sizes, [(100.0, 300.0), (100.0, 300.0), (400.0, 100.0), (250.0, 250.0)])
            self.assertEqual(pdf_page_count(output), 4)

    def test_merge_preserves_each_source_page_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sources = []
            for idx, count in enumerate((5, 1, 12), start=1):
                path = root / f"doc_{idx}.pdf"
                _make_pdf(path, [(210, 297)] * count)
                sources.append(path)
            output = root / "joined.pdf"
            total = merge_pdfs(sources, output)
            self.assertEqual(total, 18)
            self.assertEqual(pdf_page_count(output), 18)

    def test_merge_rejects_empty_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                merge_pdfs([], Path(tmp) / "out.pdf")

    def test_merge_reports_missing_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            present = root / "present.pdf"
            _make_pdf(present, [(200, 200)])
            with self.assertRaises(FileNotFoundError):
                merge_pdfs([present, root / "missing.pdf"], root / "out.pdf")

    def test_merge_of_many_small_pdfs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sources = []
            for idx in range(30):
                path = root / f"part_{idx:02d}.pdf"
                _make_pdf(path, [(100 + idx, 200)])
                sources.append(path)
            output = root / "big_merge.pdf"
            total = merge_pdfs(sources, output)
            self.assertEqual(total, 30)
            reader = PdfReader(str(output))
            self.assertEqual(float(reader.pages[0].mediabox.width), 100.0)
            self.assertEqual(float(reader.pages[29].mediabox.width), 129.0)


if __name__ == "__main__":
    unittest.main()
