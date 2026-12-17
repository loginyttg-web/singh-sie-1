"""Size-limit policy tests: inputs and outputs are hard-capped at 1.9 GB."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("API_ID", "123456")
os.environ.setdefault("API_HASH", "test_api_hash")
os.environ.setdefault("BOT_TOKEN", "123456789:test_token")
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="filetools-test-data-"))

import config

PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
HARD_CAP_MB = 1945  # 1.9 GB in MiB

_PRINT_SIZES = (
    "import sys; sys.path.insert(0, sys.argv[1]);"
    "import config;"
    "print(config.MAX_FILE_SIZE_MB, config.MAX_OUTPUT_SIZE_MB,"
    " config.MAX_FILE_SIZE_BYTES, config.MAX_OUTPUT_SIZE_BYTES)"
)


def _read_config(extra_env: dict[str, str]) -> tuple[int, int, int, int]:
    """Import config in a clean subprocess so env overrides are fully isolated."""
    with tempfile.TemporaryDirectory(prefix="filetools-cfg-") as tmp:
        env = {
            "API_ID": "123456",
            "API_HASH": "test_api_hash",
            "BOT_TOKEN": "test_token",
            "DATA_DIR": tmp,
            "PATH": os.environ.get("PATH", ""),
        }
        env.update(extra_env)
        result = subprocess.run(
            [sys.executable, "-c", _PRINT_SIZES, PROJECT_ROOT],
            cwd=tmp, env=env, capture_output=True, text=True, check=True,
        )
        out = result.stdout.split()
        return tuple(int(part) for part in out)  # type: ignore[return-value]


class SizeLimitPolicyTests(unittest.TestCase):
    def test_default_limits_are_19gb(self):
        file_mb, output_mb, file_bytes, output_bytes = _read_config({})
        self.assertEqual(file_mb, HARD_CAP_MB)
        self.assertEqual(output_mb, HARD_CAP_MB)
        self.assertEqual(file_bytes, HARD_CAP_MB * 1024 * 1024)
        self.assertEqual(output_bytes, HARD_CAP_MB * 1024 * 1024)

    def test_env_cannot_raise_limits_above_hard_cap(self):
        file_mb, output_mb, file_bytes, output_bytes = _read_config(
            {"MAX_FILE_SIZE_MB": "4096", "MAX_OUTPUT_SIZE_MB": "3000"}
        )
        self.assertEqual(file_mb, HARD_CAP_MB)
        self.assertEqual(output_mb, HARD_CAP_MB)
        self.assertLessEqual(file_bytes, HARD_CAP_MB * 1024 * 1024)
        self.assertLessEqual(output_bytes, HARD_CAP_MB * 1024 * 1024)

    def test_env_can_lower_limits(self):
        file_mb, output_mb, _, _ = _read_config(
            {"MAX_FILE_SIZE_MB": "500", "MAX_OUTPUT_SIZE_MB": "800"}
        )
        self.assertEqual(file_mb, 500)
        self.assertEqual(output_mb, 800)

    def test_imported_config_respects_policy(self):
        self.assertLessEqual(config.MAX_FILE_SIZE_MB, HARD_CAP_MB)
        self.assertLessEqual(config.MAX_OUTPUT_SIZE_MB, HARD_CAP_MB)
        self.assertLessEqual(config.MAX_FILE_SIZE_BYTES, HARD_CAP_MB * 1024 * 1024)
        self.assertLessEqual(config.MAX_OUTPUT_SIZE_BYTES, HARD_CAP_MB * 1024 * 1024)


if __name__ == "__main__":
    unittest.main()
