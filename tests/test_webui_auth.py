import json
import os
import sys
import tempfile
import unittest
from pathlib import Path


WEBUI_ROOT = Path(__file__).resolve().parents[1] / "assets" / "webui"
sys.path.insert(0, str(WEBUI_ROOT))

from ufi103s_webui.auth import (  # noqa: E402
    LoginLimiter,
    PasswordStore,
    PasswordValidationError,
    SessionStore,
)


class PasswordStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.data_path = Path(self.temporary_directory.name) / "state" / "data.json"
        self.store = PasswordStore(self.data_path)

    def test_initial_password_is_plaintext_and_private(self) -> None:
        self.store.ensure_initialized()

        document = json.loads(self.data_path.read_text(encoding="utf-8"))
        self.assertEqual({"password": "1"}, document)
        self.assertEqual(0o600, self.data_path.stat().st_mode & 0o777)
        self.assertEqual(0o700, self.data_path.parent.stat().st_mode & 0o777)
        self.assertTrue(self.store.verify("1"))

    def test_change_rejects_wrong_password_without_rewriting_file(self) -> None:
        self.store.ensure_initialized()
        before = self.data_path.read_bytes()

        with self.assertRaisesRegex(PasswordValidationError, "当前密码不正确"):
            self.store.change("wrong", "new-password")

        self.assertEqual(before, self.data_path.read_bytes())

    def test_change_persists_only_unicode_password_in_plaintext(self) -> None:
        self.store.ensure_initialized()

        self.store.change("1", "设备密码")

        document = json.loads(self.data_path.read_text(encoding="utf-8"))
        self.assertEqual({"password": "设备密码"}, document)
        self.assertIn("设备密码", self.data_path.read_text(encoding="utf-8"))
        self.assertTrue(self.store.verify("设备密码"))
        self.assertFalse(self.store.verify("1"))


class MemorySecurityStateTests(unittest.TestCase):
    def test_login_limiter_blocks_then_recovers(self) -> None:
        now = [100.0]
        limiter = LoginLimiter(
            maximum_failures=2,
            window_seconds=60,
            block_seconds=10,
            clock=lambda: now[0],
        )
        limiter.record_failure("192.0.2.1")
        limiter.record_failure("192.0.2.1")
        self.assertEqual(10, limiter.retry_after("192.0.2.1"))

        now[0] = 111.0
        self.assertEqual(0, limiter.retry_after("192.0.2.1"))

    def test_session_rotation_revokes_previous_token(self) -> None:
        sessions = SessionStore(lifetime_seconds=60)
        first = sessions.create()

        second = sessions.rotate(first.token)

        self.assertIsNone(sessions.authenticate(first.token))
        self.assertIsNotNone(sessions.authenticate(second.token))
        self.assertNotEqual(first.csrf_token, second.csrf_token)


if __name__ == "__main__":
    unittest.main()
