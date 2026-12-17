"""登录密码、会话与内存限流。"""

from __future__ import annotations

import hmac
import json
import math
import os
import secrets
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


class PasswordStoreError(RuntimeError):
    """密码文件不可读取或写入时抛出。"""


class PasswordValidationError(ValueError):
    """新密码不符合输入规则时抛出。"""


class PasswordStore:
    """仅将 WebUI 登录密码明文保存在 data.json 中。"""

    DEFAULT_PASSWORD = "1"
    MAX_PASSWORD_LENGTH = 128

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path

    def ensure_initialized(self, reset: bool = False) -> None:
        with self._lock:
            self._prepare_directory()
            if reset or not self._path.exists():
                self._write(self.DEFAULT_PASSWORD)
                return
            self._read()
            os.chmod(self._path, 0o600)

    def verify(self, candidate: str) -> bool:
        with self._lock:
            stored = self._read()
            return hmac.compare_digest(stored.encode("utf-8"), candidate.encode("utf-8"))

    def change(self, current_password: str, new_password: str) -> None:
        self._validate_new_password(new_password)
        with self._lock:
            stored = self._read()
            if not hmac.compare_digest(
                stored.encode("utf-8"), current_password.encode("utf-8")
            ):
                raise PasswordValidationError("当前密码不正确")
            self._write(new_password)

    def _prepare_directory(self) -> None:
        try:
            self._path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(self._path.parent, 0o700)
        except OSError as exc:
            raise PasswordStoreError(f"无法准备密码目录：{exc}") from exc

    def _read(self) -> str:
        try:
            with self._path.open("r", encoding="utf-8") as handle:
                document = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            raise PasswordStoreError(f"无法读取密码文件：{exc}") from exc

        if (
            not isinstance(document, dict)
            or set(document) != {"password"}
            or not isinstance(document["password"], str)
        ):
            raise PasswordStoreError("data.json 只能包含字符串字段 password")

        password = document["password"]
        if not password or len(password) > self.MAX_PASSWORD_LENGTH:
            raise PasswordStoreError("data.json 中的密码长度无效")
        return password

    def _write(self, password: str) -> None:
        temporary_path: Path | None = None
        try:
            descriptor, temporary_name = tempfile.mkstemp(
                dir=self._path.parent, prefix=".data.", suffix=".json"
            )
            temporary_path = Path(temporary_name)
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(
                    {"password": password},
                    handle,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_path, self._path)
            temporary_path = None
            os.chmod(self._path, 0o600)
            directory_descriptor = os.open(self._path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_descriptor)
            finally:
                os.close(directory_descriptor)
        except OSError as exc:
            raise PasswordStoreError(f"无法写入密码文件：{exc}") from exc
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    def _validate_new_password(self, password: str) -> None:
        if not password:
            raise PasswordValidationError("新密码不能为空")
        if len(password) > self.MAX_PASSWORD_LENGTH:
            raise PasswordValidationError(
                f"新密码不能超过 {self.MAX_PASSWORD_LENGTH} 个字符"
            )
        if any(ord(character) < 32 or ord(character) == 127 for character in password):
            raise PasswordValidationError("新密码不能包含控制字符")


@dataclass(frozen=True)
class SessionCredentials:
    token: str
    csrf_token: str
    expires_at: float


class SessionStore:
    """会话仅存在内存中，服务重启后自然失效。"""

    def __init__(self, lifetime_seconds: int = 12 * 60 * 60) -> None:
        self._lifetime_seconds = lifetime_seconds
        self._sessions: dict[str, SessionCredentials] = {}
        self._lock = threading.Lock()

    @property
    def lifetime_seconds(self) -> int:
        return self._lifetime_seconds

    def create(self) -> SessionCredentials:
        credentials = SessionCredentials(
            token=secrets.token_urlsafe(32),
            csrf_token=secrets.token_urlsafe(32),
            expires_at=time.monotonic() + self._lifetime_seconds,
        )
        with self._lock:
            self._prune_locked()
            self._sessions[credentials.token] = credentials
        return credentials

    def authenticate(self, token: str | None) -> SessionCredentials | None:
        if not token:
            return None
        with self._lock:
            self._prune_locked()
            return self._sessions.get(token)

    def revoke(self, token: str | None) -> None:
        if not token:
            return
        with self._lock:
            self._sessions.pop(token, None)

    def rotate(self, old_token: str | None) -> SessionCredentials:
        with self._lock:
            self._sessions.clear()
        return self.create()

    def _prune_locked(self) -> None:
        now = time.monotonic()
        expired = [
            token
            for token, session in self._sessions.items()
            if session.expires_at <= now
        ]
        for token in expired:
            self._sessions.pop(token, None)


@dataclass
class _LoginWindow:
    failures: int = 0
    window_started_at: float = 0.0
    blocked_until: float = 0.0


class LoginLimiter:
    """以客户端 IP 为键限制连续猜密码，状态不落盘。"""

    def __init__(
        self,
        maximum_failures: int = 5,
        window_seconds: int = 300,
        block_seconds: int = 30,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._maximum_failures = maximum_failures
        self._window_seconds = window_seconds
        self._block_seconds = block_seconds
        self._clock = clock
        self._windows: dict[str, _LoginWindow] = {}
        self._lock = threading.Lock()

    def retry_after(self, client_id: str) -> int:
        with self._lock:
            window = self._windows.get(client_id)
            if window is None:
                return 0
            remaining = window.blocked_until - self._clock()
            if remaining <= 0:
                return 0
            return max(1, math.ceil(remaining))

    def record_failure(self, client_id: str) -> None:
        now = self._clock()
        with self._lock:
            window = self._windows.setdefault(client_id, _LoginWindow())
            if now - window.window_started_at > self._window_seconds:
                window.failures = 0
                window.window_started_at = now
            window.failures += 1
            if window.failures >= self._maximum_failures:
                window.blocked_until = now + self._block_seconds
                window.failures = 0
                window.window_started_at = now

    def record_success(self, client_id: str) -> None:
        with self._lock:
            self._windows.pop(client_id, None)
