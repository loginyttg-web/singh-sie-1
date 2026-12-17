import asyncio
import os
import tempfile
import unittest

os.environ.setdefault("API_ID", "123456")
os.environ.setdefault("API_HASH", "test_api_hash")
os.environ.setdefault("BOT_TOKEN", "123456789:test_token")
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="filetools-test-data-"))

from services.ui import (
    DebouncedEditor,
    debounced_edit,
    edit_message_safe,
    human_size,
    percent_of,
    progress_bar,
)


class FakeClient:
    def __init__(self):
        self.edits = []

    async def edit_message(self, chat_id, message_id, text, buttons=None, link_preview=False):
        self.edits.append(text)


class FormattingTests(unittest.TestCase):
    def test_human_size(self):
        self.assertEqual(human_size(0), "0 B")
        self.assertEqual(human_size(999), "999 B")
        self.assertEqual(human_size(2048), "2.0 KB")
        self.assertEqual(human_size(5 * 1024 * 1024), "5.0 MB")

    def test_percent_of_clamps(self):
        self.assertEqual(percent_of(0, 0), 0)
        self.assertEqual(percent_of(5, 10), 50)
        self.assertEqual(percent_of(50, 10), 100)
        self.assertEqual(percent_of(-5, 10), 0)

    def test_progress_bar(self):
        self.assertEqual(progress_bar(0, 10, 4), "<code>░░░░</code>")
        self.assertEqual(progress_bar(10, 10, 4), "<code>████</code>")
        self.assertEqual(progress_bar(5, 10, 4), "<code>██░░</code>")
        self.assertEqual(progress_bar(1, 0, 4), "<code>░░░░</code>")


class DebouncedEditorTests(unittest.TestCase):
    def test_skips_duplicate_text(self):
        async def run():
            client = FakeClient()
            editor = DebouncedEditor()
            await editor.submit(client, 3, 4, "same", None, immediate=True)
            await editor.submit(client, 3, 4, "same", None, immediate=True)
            await editor.submit(client, 3, 4, "changed", None, immediate=True)
            return client.edits

        edits = asyncio.run(run())
        self.assertEqual(edits, ["same", "changed"])

    def test_debounce_coalesces_and_flushes_latest(self):
        async def run():
            client = FakeClient()
            editor = DebouncedEditor()
            await editor.submit(client, 5, 6, "v1", None, delay=0.05)
            await editor.submit(client, 5, 6, "v2", None, delay=0.05)
            await editor.submit(client, 5, 6, "v3", None, delay=0.05)
            await asyncio.sleep(0.15)
            return client.edits

        edits = asyncio.run(run())
        self.assertEqual(edits, ["v3"])

    def test_plain_edit_cancels_stale_debounce(self):
        async def run():
            client = FakeClient()
            # A stale update is pending on the registered editor...
            await debounced_edit(client, 7, 8, "stale", None, delay=0.05)
            # ...but a transition edits the message immediately.
            await edit_message_safe(client, 7, 8, "transition")
            await asyncio.sleep(0.15)
            return client.edits

        edits = asyncio.run(run())
        self.assertEqual(edits, ["transition"])

    def test_edit_message_safe_skips_noop(self):
        async def run():
            client = FakeClient()
            first = await edit_message_safe(client, 9, 9, "text")
            second = await edit_message_safe(client, 9, 9, "text")
            third = await edit_message_safe(client, 9, 9, "other")
            return first, second, third, client.edits

        first, second, third, edits = asyncio.run(run())
        self.assertTrue(first)
        self.assertTrue(second)  # considered done without a network call
        self.assertTrue(third)
        self.assertEqual(edits, ["text", "other"])


if __name__ == "__main__":
    unittest.main()
