#!/usr/bin/python3
"""UFI103S WebUI 的零依赖 HTTP 服务入口。"""

from __future__ import annotations

import hmac
import json
import os
import sys
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from threading import Lock
from typing import cast
from urllib.parse import urlsplit

from ufi103s_webui.auth import (
    LoginLimiter,
    PasswordStore,
    PasswordStoreError,
    PasswordValidationError,
    SessionCredentials,
    SessionStore,
)
from ufi103s_webui.system_control import SystemControlError, SystemController


DEFAULT_DATA_PATH = Path("/var/lib/ufi103s-webui/data.json")
STATIC_ROOT = Path(__file__).resolve().parent / "static"
SESSION_COOKIE = "ufi103s_session"
MAX_REQUEST_BYTES = 16 * 1024
STATIC_FILES: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/base.css": ("base.css", "text/css; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
}


class ApiError(RuntimeError):
    def __init__(self, status: HTTPStatus, message: str, code: str = "error") -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code


class WebUIServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address: tuple[str, int],
        password_store: PasswordStore,
        session_store: SessionStore,
        login_limiter: LoginLimiter,
        system_controller: SystemController,
    ) -> None:
        self.password_store = password_store
        self.session_store = session_store
        self.login_limiter = login_limiter
        self.system_controller = system_controller
        self.operation_lock = Lock()
        super().__init__(address, WebUIRequestHandler)

    def server_bind(self) -> None:
        # 跳过 HTTPServer 默认的反向 DNS 查询，离线设备启动时无需等待解析器。
        TCPServer.server_bind(self)
        self.server_name = "ufi103s-webui"
        self.server_port = self.server_address[1]


class WebUIRequestHandler(BaseHTTPRequestHandler):
    server: WebUIServer
    server_version = "ufi103s-webui"
    sys_version = ""
    timeout = 15

    def do_GET(self) -> None:
        self._guard_request()

    def do_POST(self) -> None:
        self._guard_request()

    def version_string(self) -> str:
        return self.server_version

    def log_message(self, message_format: str, *arguments: object) -> None:
        # 不记录请求体和请求头，避免登录密码或 Wi-Fi 密码进入日志。
        message = message_format % arguments
        print(f"webui: {self.client_address[0]} {message}", file=sys.stderr)

    def _guard_request(self) -> None:
        try:
            if self.command == "GET":
                self._handle_get()
            elif self.command == "POST":
                self._handle_post()
        except ApiError as exc:
            self._send_json(
                exc.status,
                {"ok": False, "error": exc.message, "code": exc.code},
            )
        except SystemControlError as exc:
            self._send_json(
                HTTPStatus.BAD_GATEWAY,
                {"ok": False, "error": str(exc), "code": "system_operation_failed"},
            )
        except PasswordStoreError:
            print("webui: 密码文件读取或写入失败", file=sys.stderr)
            self._send_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"ok": False, "error": "WebUI 密码存储不可用", "code": "password_store_failed"},
            )
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:
            print("webui: 未处理的内部错误", file=sys.stderr)
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"ok": False, "error": "服务内部错误", "code": "internal_error"},
            )

    def _handle_get(self) -> None:
        path = urlsplit(self.path).path
        if path in STATIC_FILES:
            self._serve_static(path)
            return
        if path == "/api/session":
            session = self._authenticated_session()
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "authenticated": session is not None,
                    "csrf_token": session.csrf_token if session else None,
                },
            )
            return
        if path == "/api/status":
            self._require_session()
            with self.server.operation_lock:
                status = self.server.system_controller.get_status()
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "status": status},
            )
            return
        raise ApiError(HTTPStatus.NOT_FOUND, "接口不存在", "not_found")

    def _handle_post(self) -> None:
        self._validate_origin()
        path = urlsplit(self.path).path
        if path == "/api/login":
            self._login()
            return

        session_token = self._cookie_token()
        session = self._require_session()
        self._validate_csrf(session)
        if path == "/api/logout":
            self.server.session_store.revoke(session_token)
            self._send_json(
                HTTPStatus.OK,
                {"ok": True},
                cookie=f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0",
            )
            return
        if path == "/api/mode":
            self._change_mode()
            return
        if path == "/api/wifi/scan":
            self._scan_wifi()
            return
        if path == "/api/wifi/connect":
            self._connect_wifi()
            return
        if path == "/api/password":
            self._change_password(session_token)
            return
        raise ApiError(HTTPStatus.NOT_FOUND, "接口不存在", "not_found")

    def _login(self) -> None:
        client_id = self.client_address[0]
        retry_after = self.server.login_limiter.retry_after(client_id)
        if retry_after:
            self._send_json(
                HTTPStatus.TOO_MANY_REQUESTS,
                {
                    "ok": False,
                    "error": f"尝试次数过多，请在 {retry_after} 秒后重试",
                    "code": "login_rate_limited",
                },
                extra_headers={"Retry-After": str(retry_after)},
            )
            return

        body = self._read_json_body()
        password = body.get("password")
        if not isinstance(password, str):
            raise ApiError(HTTPStatus.BAD_REQUEST, "请输入登录密码", "invalid_password")
        if not self.server.password_store.verify(password):
            self.server.login_limiter.record_failure(client_id)
            raise ApiError(HTTPStatus.UNAUTHORIZED, "密码不正确", "invalid_password")

        self.server.login_limiter.record_success(client_id)
        old_token = self._cookie_token()
        self.server.session_store.revoke(old_token)
        session = self.server.session_store.create()
        self._send_json(
            HTTPStatus.OK,
            {"ok": True, "authenticated": True, "csrf_token": session.csrf_token},
            cookie=self._session_cookie(session),
        )

    def _change_mode(self) -> None:
        body = self._read_json_body()
        mode = body.get("mode")
        if not isinstance(mode, str):
            raise ApiError(HTTPStatus.BAD_REQUEST, "缺少目标模式", "invalid_mode")
        with self.server.operation_lock:
            self.server.system_controller.set_mode(mode)
            status = self.server.system_controller.get_status()
        self._send_json(HTTPStatus.OK, {"ok": True, "status": status})

    def _scan_wifi(self) -> None:
        self._read_json_body(allow_empty=True)
        with self.server.operation_lock:
            scan = self.server.system_controller.scan_wifi()
        if scan["error"]:
            raise SystemControlError(str(scan["error"]))
        self._send_json(HTTPStatus.OK, {"ok": True, "wifi": scan})

    def _connect_wifi(self) -> None:
        body = self._read_json_body()
        ssid = body.get("ssid")
        password = body.get("password", "")
        if not isinstance(ssid, str) or not isinstance(password, str):
            raise ApiError(HTTPStatus.BAD_REQUEST, "Wi-Fi 参数无效", "invalid_wifi")
        with self.server.operation_lock:
            result = self.server.system_controller.connect_wifi(ssid, password)
            status = self.server.system_controller.get_status()
        self._send_json(HTTPStatus.OK, {"ok": True, "result": result, "status": status})

    def _change_password(self, session_token: str | None) -> None:
        body = self._read_json_body()
        current_password = body.get("current_password")
        new_password = body.get("new_password")
        if not isinstance(current_password, str) or not isinstance(new_password, str):
            raise ApiError(HTTPStatus.BAD_REQUEST, "密码参数无效", "invalid_password")
        try:
            self.server.password_store.change(current_password, new_password)
        except PasswordValidationError as exc:
            code = (
                "invalid_current_password"
                if str(exc) == "当前密码不正确"
                else "invalid_new_password"
            )
            status = HTTPStatus.UNAUTHORIZED if code == "invalid_current_password" else HTTPStatus.BAD_REQUEST
            raise ApiError(status, str(exc), code) from exc

        session = self.server.session_store.rotate(session_token)
        self._send_json(
            HTTPStatus.OK,
            {"ok": True, "csrf_token": session.csrf_token},
            cookie=self._session_cookie(session),
        )

    def _serve_static(self, path: str) -> None:
        filename, content_type = STATIC_FILES[path]
        static_path = STATIC_ROOT / filename
        try:
            content = static_path.read_bytes()
        except OSError as exc:
            raise ApiError(HTTPStatus.NOT_FOUND, "静态资源不存在", "not_found") from exc
        self._send_bytes(HTTPStatus.OK, content, content_type)

    def _authenticated_session(self) -> SessionCredentials | None:
        return self.server.session_store.authenticate(self._cookie_token())

    def _require_session(self) -> SessionCredentials:
        session = self._authenticated_session()
        if session is None:
            raise ApiError(HTTPStatus.UNAUTHORIZED, "请先登录", "authentication_required")
        return session

    def _validate_csrf(self, session: SessionCredentials) -> None:
        supplied = self.headers.get("X-CSRF-Token", "")
        if not hmac.compare_digest(supplied.encode("utf-8"), session.csrf_token.encode("utf-8")):
            raise ApiError(HTTPStatus.FORBIDDEN, "请求校验失败，请刷新页面", "csrf_failed")

    def _validate_origin(self) -> None:
        origin = self.headers.get("Origin")
        if origin is None:
            return
        host = self.headers.get("Host", "")
        if origin != f"http://{host}":
            raise ApiError(HTTPStatus.FORBIDDEN, "拒绝跨站请求", "origin_rejected")

    def _read_json_body(self, allow_empty: bool = False) -> dict[str, object]:
        content_length = self.headers.get("Content-Length")
        if content_length is None:
            if allow_empty:
                return {}
            raise ApiError(HTTPStatus.LENGTH_REQUIRED, "缺少请求体", "body_required")
        try:
            length = int(content_length)
        except ValueError as exc:
            raise ApiError(HTTPStatus.BAD_REQUEST, "请求体长度无效", "invalid_body") from exc
        if length < 0 or length > MAX_REQUEST_BYTES:
            raise ApiError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "请求体过大", "body_too_large")
        if length == 0 and allow_empty:
            return {}

        content_type = self.headers.get("Content-Type", "").partition(";")[0].strip().lower()
        if content_type != "application/json":
            raise ApiError(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "仅支持 JSON 请求", "invalid_content_type")
        payload = self.rfile.read(length)
        try:
            document = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ApiError(HTTPStatus.BAD_REQUEST, "JSON 格式无效", "invalid_json") from exc
        if not isinstance(document, dict):
            raise ApiError(HTTPStatus.BAD_REQUEST, "JSON 根节点必须是对象", "invalid_json")
        return cast(dict[str, object], document)

    def _cookie_token(self) -> str | None:
        raw_cookie = self.headers.get("Cookie", "")
        if not raw_cookie:
            return None
        cookie = SimpleCookie()
        try:
            cookie.load(raw_cookie)
        except Exception:
            return None
        morsel = cookie.get(SESSION_COOKIE)
        return morsel.value if morsel else None

    def _session_cookie(self, session: SessionCredentials) -> str:
        lifetime = self.server.session_store.lifetime_seconds
        return (
            f"{SESSION_COOKIE}={session.token}; Path=/; HttpOnly; "
            f"SameSite=Strict; Max-Age={lifetime}"
        )

    def _send_json(
        self,
        status: HTTPStatus,
        document: dict[str, object],
        cookie: str | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        content = json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers = dict(extra_headers or {})
        if cookie:
            headers["Set-Cookie"] = cookie
        self._send_bytes(status, content, "application/json; charset=utf-8", headers)

    def _send_bytes(
        self,
        status: HTTPStatus,
        content: bytes,
        content_type: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
        )
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(content)


def build_server(
    host: str = "0.0.0.0",
    port: int = 80,
    data_path: Path = DEFAULT_DATA_PATH,
    system_controller: SystemController | None = None,
) -> WebUIServer:
    password_store = PasswordStore(data_path)
    password_store.ensure_initialized()
    return WebUIServer(
        (host, port),
        password_store,
        SessionStore(),
        LoginLimiter(),
        system_controller or SystemController(),
    )


def main() -> int:
    host = os.environ.get("UFI103S_WEBUI_HOST", "0.0.0.0")
    try:
        port = int(os.environ.get("UFI103S_WEBUI_PORT", "80"))
    except ValueError:
        print("UFI103S_WEBUI_PORT 必须是整数", file=sys.stderr)
        return 2
    if not 1 <= port <= 65535:
        print("UFI103S_WEBUI_PORT 必须在 1–65535 之间", file=sys.stderr)
        return 2
    data_path = Path(os.environ.get("UFI103S_WEBUI_DATA", str(DEFAULT_DATA_PATH)))
    server = build_server(host, port, data_path)
    print(f"UFI103S WebUI 已监听 http://{host}:{port}", file=sys.stderr, flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
