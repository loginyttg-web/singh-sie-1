import os
import tempfile
import unittest

# A harmless local config is sufficient for unit tests.
os.environ.setdefault("API_ID", "123456")
os.environ.setdefault("API_HASH", "test_api_hash")
os.environ.setdefault("BOT_TOKEN", "123456789:test_token")
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="filetools-test-data-"))

from services.file_validation import safe_new_filename


class SafeFilenameTests(unittest.TestCase):
    def test_extension_is_preserved(self):
        self.assertEqual(safe_new_filename("Railway Notes", "old.PDF"), "Railway Notes.PDF")

    def test_wrong_extension_is_replaced(self):
        self.assertEqual(safe_new_filename("renamed.txt", "original.zip"), "renamed.zip")

    def test_path_components_are_removed(self):
        self.assertEqual(safe_new_filename("../../safe-name", "document.docx"), "safe-name.docx")

    def test_empty_name_is_rejected(self):
        with self.assertRaises(ValueError):
            safe_new_filename("...", "old.pdf")


if __name__ == "__main__":
    unittest.main()
