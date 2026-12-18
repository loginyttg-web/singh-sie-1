import unittest

from services.ui import upload_progress_text, _duration


class UploadProgressTests(unittest.TestCase):
    def test_upload_card_shows_speed_and_estimated_time(self):
        text = upload_progress_text("Uploading file", "📄 File", 50 * 1024 * 1024,
                                   100 * 1024 * 1024, 10 * 1024 * 1024, 5)
        self.assertIn("Speed:", text)
        self.assertIn("ETA:", text)
        self.assertIn("5s", text)

    def test_upload_card_handles_initial_estimation(self):
        text = upload_progress_text("Uploading file", "📄 File", 0, 100)
        self.assertIn("Estimating speed", text)

    def test_duration_formatting(self):
        self.assertEqual(_duration(125), "2m 5s")
        self.assertEqual(_duration(3660), "1h 1m")


if __name__ == "__main__":
    unittest.main()
