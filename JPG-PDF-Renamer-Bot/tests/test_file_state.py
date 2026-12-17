import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("API_ID", "123456")
os.environ.setdefault("API_HASH", "test_api_hash")
os.environ.setdefault("BOT_TOKEN", "123456789:test_token")
os.environ.setdefault("ADMIN_IDS", "123")
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="filetools-state-test-data-"))

from services import file_state as state


class JsonFileStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="json-state-test-")
        state.STATE_PATH = Path(self.tmp.name) / "state.json"
        state.initialize()

    def tearDown(self):
        self.tmp.cleanup()

    def test_state_is_plain_json_and_persists_across_calls(self):
        state.upsert_user(123, "tester", "Test User")
        job_id = state.create_job(123, 123)
        state.update_job(job_id, folder=str(Path(self.tmp.name) / "job"))
        self.assertEqual(state.get_job(job_id, 123)["status"], "collecting")
        raw = state.STATE_PATH.read_bytes()
        self.assertTrue(raw.startswith(b"{"))
        self.assertNotEqual(raw[:16], b"SQLite format 3\x00")

    def test_500_photos_batches_duplicate_guard_and_message_order(self):
        job_id = state.create_job(123, 123)
        for message_id in range(500, 0, -1):
            inserted = state.add_job_photo(job_id, message_id, f"/tmp/photo_{message_id}.jpg", f"{message_id}.jpg", 100)
            self.assertTrue(inserted)
        self.assertFalse(state.add_job_photo(job_id, 300, "/tmp/dup.jpg", "duplicate.jpg", 200))
        photos = state.list_job_photos(job_id)
        self.assertEqual(len(photos), 500)
        self.assertEqual([p["message_id"] for p in photos], list(range(1, 501)))
        self.assertEqual(state.count_job_photos(job_id), 500)
        job = state.get_job(job_id)
        self.assertEqual(job["total_images"], 500)
        self.assertEqual(job["total_input_bytes"], 50_000)

    def test_remove_last_photo_uses_highest_message_id(self):
        job_id = state.create_job(5, 5)
        state.add_job_photo(job_id, 8, "/tmp/8.jpg", "8.jpg", 80)
        state.add_job_photo(job_id, 12, "/tmp/12.jpg", "12.jpg", 120)
        removed = state.remove_last_photo(job_id)
        self.assertEqual(removed["message_id"], 12)
        self.assertEqual(state.count_job_photos(job_id), 1)
        self.assertEqual(state.get_job(job_id)["total_input_bytes"], 80)

    def test_rename_session_and_usage_counters(self):
        state.upsert_user(123, "tester", "Test User")
        state.set_rename_session(123, 123, "waiting_name", "/tmp/source.pdf", "source.pdf", 42, "application/pdf", "renamed.pdf")
        session = state.get_rename_session(123)
        self.assertEqual(session["proposed_name"], "renamed.pdf")
        state.record_rename(123, "source.pdf", "renamed.pdf", 42)
        state.record_pdf_success(123, 500)
        self.assertEqual(state.user_usage(123), {
            "completed_pdfs": 1, "photos_processed": 500, "files_renamed": 1,
            "merges_completed": 0, "merged_pages": 0,
        })
        stats = state.overall_stats()
        self.assertEqual(stats["users"], 1)
        self.assertEqual(stats["pdfs"], 1)
        self.assertEqual(stats["photos"], 500)
        self.assertEqual(stats["renamed"], 1)
        self.assertEqual(stats["merges"], 0)
        state.delete_rename_session(123)
        self.assertIsNone(state.get_rename_session(123))

    def test_merge_session_collect_order_and_undo(self):
        state.set_merge_session(77, 77, "collecting", folder="/tmp/merge_77")
        self.assertTrue(state.add_merge_file(77, 30, "/tmp/merge_77/c.pdf", "c.pdf", 300, 3))
        self.assertTrue(state.add_merge_file(77, 10, "/tmp/merge_77/a.pdf", "a.pdf", 100, 1))
        self.assertTrue(state.add_merge_file(77, 20, "/tmp/merge_77/b.pdf", "b.pdf", 200, 2))
        # Duplicate Telegram message IDs are ignored.
        self.assertFalse(state.add_merge_file(77, 20, "/tmp/merge_77/dup.pdf", "dup.pdf", 999, 9))

        files = state.list_merge_files(77)
        self.assertEqual([f["message_id"] for f in files], [10, 20, 30])  # Telegram message order
        self.assertEqual(state.count_merge_files(77), 3)
        session = state.get_merge_session(77)
        self.assertEqual(session["total_input_bytes"], 600)
        self.assertEqual(session["total_pages"], 6)

        removed = state.remove_last_merge_file(77)
        self.assertEqual(removed["message_id"], 30)  # undo removes the last-sent PDF
        self.assertEqual(state.count_merge_files(77), 2)
        session = state.get_merge_session(77)
        self.assertEqual(session["total_input_bytes"], 300)
        self.assertEqual(session["total_pages"], 3)

        state.clear_merge_files(77)
        self.assertEqual(state.count_merge_files(77), 0)
        state.delete_merge_session(77)
        self.assertIsNone(state.get_merge_session(77))

    def test_merge_processing_recovery_and_success_counters(self):
        state.upsert_user(55, "merger", "Merger")
        state.set_merge_session(55, 55, "processing", folder="/tmp/merge_55")
        self.assertEqual(state.recover_merge_sessions_on_startup(), 1)
        session = state.get_merge_session(55)
        self.assertEqual(session["state"], "failed")
        self.assertIn("restarted", session["error_text"])

        state.record_merge_success(55, 42)
        usage = state.user_usage(55)
        self.assertEqual(usage["merges_completed"], 1)
        self.assertEqual(usage["merged_pages"], 42)
        stats = state.overall_stats()
        self.assertEqual(stats["merges"], 1)
        self.assertEqual(stats["merged_pages"], 42)

    def test_processing_job_recovery_and_orphan_detection(self):
        job_id = state.create_job(123, 123)
        folder = Path(self.tmp.name) / "job"
        folder.mkdir()
        state.update_job(job_id, folder=str(folder), status="processing")
        self.assertEqual(state.recover_processing_jobs_on_startup(), 1)
        self.assertEqual(state.get_job(job_id)["status"], "failed")
        state.update_job(job_id, folder=str(Path(self.tmp.name) / "missing"))
        affected = state.mark_orphaned_jobs_interrupted()
        self.assertEqual(len(affected), 1)
        self.assertEqual(state.get_job(job_id)["status"], "interrupted")


if __name__ == "__main__":
    unittest.main()
