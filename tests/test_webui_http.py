import http.cookiejar
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path


WEBUI_ROOT = Path(__file__).resolve().parents[1] / "assets" / "webui"
sys.path.insert(0, str(WEBUI_ROOT))

from server import build_server  # noqa: E402


class FakeSystemController:
    def __init__(self) -> None:
        self.mode = "cellular"
        self.calls: list[tuple[str, object]] = []

    def get_status(self, rescan_wifi: bool = False) -> dict[str, object]:
        del rescan_wifi
        return self._status()

    def scan_wifi(self) -> dict[str, object]:
        self.calls.append(("scan", None))
        return {
            "device": "wlan0",
            "networks": [
                {
                    "ssid": "Home Router",
                    "signal": 82,
                    "security": "WPA2",
                    "in_use": False,
                    "supported": True,
                }
            ],
            "error": None,
        }

    def set_mode(self, mode: str) -> dict[str, object]:
        self.calls.append(("mode", mode))
        self.mode = mode
        return {"mode": mode}

    def connect_wifi(self, ssid: str, password: str) -> dict[str, object]:
        self.calls.append(("wifi", (ssid, password)))
        return {"connected": True, "warning": None}

    def _status(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "modemmanager": {
                "load_state": "loaded",
                "active_state": "active" if self.mode == "cellular" else "inactive",
                "unit_file_state": "enabled" if self.mode == "cellular" else "masked",
                "available": True,
            },
            "networkmanager": {
                "load_state": "loaded",
                "active_state": "active",
                "unit_file_state": "enabled",
                "available": True,
            },
            "vocat": {
                "load_state": "not-found",
                "active_state": "inactive",
                "unit_file_state": "",
                "available": False,
            },
            "wifi": {
                "device": "wlan0",
                "connected": True,
                "connection_type": "hotspot",
                "ssid": "4G-WIFI",
                "ipv4_addresses": ["10.42.0.1/24"],
                "networks": [],
                "error": None,
            },
        }


class WebUIHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.data_path = Path(self.temporary_directory.name) / "data" / "data.json"
        self.controller = FakeSystemController()
        self.server = build_server(
            host="127.0.0.1",
            port=0,
            data_path=self.data_path,
            system_controller=self.controller,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)
        self.cookie_jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookie_jar)
        )
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"

    def _stop_server(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def request(
        self,
        method: str,
        path: str,
        body: dict[str, object] | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], dict[str, object] | str]:
        data = None if body is None else json.dumps(body).encode("utf-8")
        request_headers = dict(headers or {})
        if data is not None:
            request_headers.setdefault("Content-Type", "application/json")
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            headers=request_headers,
            method=method,
        )
        try:
            with self.opener.open(request, timeout=4) as response:
                raw = response.read()
                return response.status, dict(response.headers), self._decode(raw)
        except urllib.error.HTTPError as error:
            raw = error.read()
            return error.code, dict(error.headers), self._decode(raw)

    @staticmethod
    def _decode(raw: bytes) -> dict[str, object] | str:
        text = raw.decode("utf-8")
        try:
            document = json.loads(text)
        except json.JSONDecodeError:
            return text
        return document

    def login(self) -> str:
        status, _headers, payload = self.request(
            "POST", "/api/login", {"password": "1"}
        )
        self.assertEqual(200, status)
        self.assertIsInstance(payload, dict)
        return str(payload["csrf_token"])

    def test_static_assets_and_auth_boundary(self) -> None:
        status, headers, page = self.request("GET", "/")
        self.assertEqual(200, status)
        self.assertIn("UFI103S 设备管理", page)
        self.assertIn('id="mode-confirm-form"', page)
        self.assertIn("选择后将先显示确认窗口", page)
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertEqual(401, self.request("GET", "/api/status")[0])

        wrong_status, _headers, wrong_payload = self.request(
            "POST", "/api/login", {"password": "wrong"}
        )
        self.assertEqual(401, wrong_status)
        self.assertEqual("invalid_password", wrong_payload["code"])

        self.login()
        status, _headers, payload = self.request("GET", "/api/status")
        self.assertEqual(200, status)
        self.assertEqual("cellular", payload["status"]["mode"])

    def test_mutation_requires_csrf_and_valid_origin(self) -> None:
        csrf_token = self.login()

        status, _headers, _payload = self.request(
            "POST", "/api/mode", {"mode": "sms_forwarding"}
        )
        self.assertEqual(403, status)
        self.assertNotIn(("mode", "sms_forwarding"), self.controller.calls)

        status, _headers, payload = self.request(
            "POST",
            "/api/mode",
            {"mode": "sms_forwarding"},
            {"X-CSRF-Token": csrf_token},
        )
        self.assertEqual(200, status)
        self.assertEqual("sms_forwarding", payload["status"]["mode"])
        self.assertIn(("mode", "sms_forwarding"), self.controller.calls)

        status, _headers, _payload = self.request(
            "POST",
            "/api/wifi/scan",
            {},
            {"X-CSRF-Token": csrf_token, "Origin": "http://attacker.invalid"},
        )
        self.assertEqual(403, status)

    def test_password_change_is_plaintext_only_state_and_rotates_session(self) -> None:
        csrf_token = self.login()
        status, _headers, payload = self.request(
            "POST",
            "/api/password",
            {"current_password": "1", "new_password": "new-password"},
            {"X-CSRF-Token": csrf_token},
        )
        self.assertEqual(200, status)
        new_csrf_token = payload["csrf_token"]

        self.assertEqual(
            {"password": "new-password"},
            json.loads(self.data_path.read_text(encoding="utf-8")),
        )
        status, _headers, _payload = self.request(
            "POST", "/api/mode", {"mode": "cellular"}, {"X-CSRF-Token": csrf_token}
        )
        self.assertEqual(403, status)
        status, _headers, _payload = self.request(
            "GET", "/api/status", headers={"X-CSRF-Token": new_csrf_token}
        )
        self.assertEqual(200, status)

    def test_wifi_credentials_are_forwarded_but_not_persisted_by_webui(self) -> None:
        csrf_token = self.login()
        wifi_password = "router-secret"
        status, _headers, payload = self.request(
            "POST",
            "/api/wifi/connect",
            {"ssid": "Home Router", "password": wifi_password},
            {"X-CSRF-Token": csrf_token},
        )

        self.assertEqual(200, status)
        self.assertTrue(payload["ok"])
        self.assertIn(("wifi", ("Home Router", wifi_password)), self.controller.calls)
        document = json.loads(self.data_path.read_text(encoding="utf-8"))
        self.assertEqual({"password": "1"}, document)
        self.assertNotIn(wifi_password, self.data_path.read_text(encoding="utf-8"))

    def test_logout_revokes_session(self) -> None:
        csrf_token = self.login()
        status, _headers, _payload = self.request(
            "POST", "/api/logout", {}, {"X-CSRF-Token": csrf_token}
        )

        self.assertEqual(200, status)
        self.assertEqual(401, self.request("GET", "/api/status")[0])


if __name__ == "__main__":
    unittest.main()
