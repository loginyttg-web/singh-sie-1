import tempfile
import unittest
from pathlib import Path

from services.fast_transfer import download_media_fast


class FakeClient:
    def __init__(self, payload):
        self.payload = payload

    def iter_download(self, media, *, offset, stride, limit, chunk_size, request_size, file_size):
        async def chunks():
            position = offset
            for _ in range(limit):
                if position >= len(self.payload):
                    break
                yield self.payload[position:position + chunk_size]
                position += stride
        return chunks()


class FastTransferTests(unittest.IsolatedAsyncioTestCase):
    async def test_parallel_lanes_write_exact_file_and_report_progress(self):
        payload = bytes((i % 251 for i in range(2 * 1024 * 1024 + 123)))
        callbacks = []
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "incoming.bin"
            result = await download_media_fast(
                FakeClient(payload), type("Message", (), {"media": object()})(), target,
                len(payload), lambda done, total: callbacks.append((done, total)),
            )
            self.assertEqual(Path(result).read_bytes(), payload)
            self.assertTrue(callbacks)
            self.assertEqual(callbacks[-1], (len(payload), len(payload)))


if __name__ == "__main__":
    unittest.main()
