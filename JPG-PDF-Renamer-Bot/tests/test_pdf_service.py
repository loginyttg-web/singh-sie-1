import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("API_ID", "123456")
os.environ.setdefault("API_HASH", "test_api_hash")
os.environ.setdefault("BOT_TOKEN", "123456789:test_token")
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="filetools-test-data-"))

try:
    from PIL import Image
    from services.pdf_service import create_pdf
    DEPS_AVAILABLE = True
except Exception:
    DEPS_AVAILABLE = False


@unittest.skipUnless(DEPS_AVAILABLE, "Pillow dependency is not installed")
class PdfServiceTests(unittest.TestCase):
    def test_creates_one_pdf_in_given_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = []
            for idx, color in enumerate(("red", "blue", "green"), start=1):
                path = root / f"{idx}.jpg"
                Image.new("RGB", (40, 50), color=color).save(path, "JPEG")
                files.append(path)
            output = root / "joined.pdf"
            create_pdf(files, output, a4=True)
            self.assertTrue(output.exists())
            self.assertGreater(output.stat().st_size, 500)
            self.assertEqual(output.read_bytes()[:5], b"%PDF-")


    def test_creates_500_page_pdf(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = []
            for idx in range(1, 501):
                path = root / f"page_{idx:04d}.jpg"
                Image.new("RGB", (24, 32), color=(idx % 255, (idx * 3) % 255, (idx * 7) % 255)).save(path, "JPEG")
                files.append(path)
            output = root / "500_pages.pdf"
            create_pdf(files, output, a4=True)
            data = output.read_bytes()
            self.assertTrue(data.startswith(b"%PDF-1.4"))
            self.assertEqual(data.count(b"/Type /Page /Parent"), 500)
            self.assertIn(b"/Count 500", data)
            self.assertTrue(data.rstrip().endswith(b"%%EOF"))


if __name__ == "__main__":
    unittest.main()
