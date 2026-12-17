import sys
import unittest
from collections.abc import Callable, Sequence
from pathlib import Path


WEBUI_ROOT = Path(__file__).resolve().parents[1] / "assets" / "webui"
sys.path.insert(0, str(WEBUI_ROOT))

from ufi103s_webui.system_control import (  # noqa: E402
    CommandResult,
    SystemControlError,
    SystemController,
)


class FakeRunner:
    def __init__(self, handler: Callable[[list[str]], CommandResult]) -> None:
        self.handler = handler
        self.calls: list[list[str]] = []
        self.secrets: list[tuple[str, ...]] = []

    def run(
        self,
        arguments: Sequence[str],
        timeout: int,
        secrets: Sequence[str] = (),
    ) -> CommandResult:
        del timeout
        call = list(arguments)
        self.calls.append(call)
        self.secrets.append(tuple(secrets))
        return self.handler(call)


def ok(stdout: str = "") -> CommandResult:
    return CommandResult(0, stdout, "")


class LiveSystemStatusTests(unittest.TestCase):
    def test_status_reflects_manual_modemmanager_and_networkmanager_state(self) -> None:
        state = {"modem": "active", "masked": False}

        def handle(arguments: list[str]) -> CommandResult:
            return self._handle_status_command(arguments, state)

        controller = SystemController(runner=FakeRunner(handle))
        first = controller.get_status()
        self.assertEqual("cellular", first["mode"])
        self.assertEqual("hotspot", first["wifi"]["connection_type"])
        self.assertEqual("4G-WIFI", first["wifi"]["ssid"])

        # 模拟用户在 SSH 中执行了 ufi103s-modemmanager disable。
        state.update({"modem": "inactive", "masked": True})
        second = controller.get_status()
        self.assertEqual("sms_forwarding", second["mode"])

    @staticmethod
    def _handle_status_command(
        arguments: list[str], state: dict[str, object]
    ) -> CommandResult:
        command = arguments[0]
        if command == "/usr/bin/systemctl":
            unit = arguments[2]
            if unit == "ModemManager.service":
                unit_file = "masked" if state["masked"] else "enabled"
                return ok(
                    f"LoadState=loaded\nActiveState={state['modem']}\n"
                    f"UnitFileState={unit_file}\n"
                )
            if unit == "NetworkManager.service":
                return ok("LoadState=loaded\nActiveState=active\nUnitFileState=enabled\n")
            return ok("LoadState=not-found\nActiveState=inactive\nUnitFileState=\n")
        if command != "/usr/bin/nmcli":
            return CommandResult(127, "", "unexpected command")
        if "device" in arguments and "status" in arguments:
            return ok("usb0:ethernet\nwlan0:wifi\n")
        if "connection" in arguments and "show" in arguments and "--active" in arguments:
            return ok("11111111-1111-1111-1111-111111111111:802-11-wireless:wlan0\n")
        if "connection" in arguments and "show" in arguments and "uuid" in arguments:
            return ok("802-11-wireless.mode:ap\n802-11-wireless.ssid:4G-WIFI\n")
        if "device" in arguments and "show" in arguments:
            return ok("IP4.ADDRESS[1]:10.42.0.1/24\n")
        if "wifi" in arguments and "list" in arguments:
            return ok("*:4G-WIFI:76:WPA2\n:Neighbor:48:WPA2 WPA3\n:Open:32:\n")
        return CommandResult(2, "", "unexpected nmcli invocation")


class SystemMutationTests(unittest.TestCase):
    def test_mode_switch_calls_canonical_service_tools_and_verifies_result(self) -> None:
        modem_state = {"active": "active", "unit_file": "enabled"}

        def handle(arguments: list[str]) -> CommandResult:
            if arguments == ["/usr/local/sbin/ufi103s-modemmanager", "disable"]:
                modem_state.update({"active": "inactive", "unit_file": "masked"})
                return ok()
            if arguments == ["/usr/local/sbin/ufi103s-modemmanager", "enable"]:
                modem_state.update({"active": "active", "unit_file": "enabled"})
                return ok()
            if arguments[0] == "/usr/bin/systemctl":
                if arguments[2] == "ModemManager.service":
                    return ok(
                        f"LoadState=loaded\nActiveState={modem_state['active']}\n"
                        f"UnitFileState={modem_state['unit_file']}\n"
                    )
                return ok("LoadState=not-found\nActiveState=inactive\nUnitFileState=\n")
            return CommandResult(2, "", "unexpected command")

        runner = FakeRunner(handle)
        controller = SystemController(runner=runner)
        self.assertEqual("sms_forwarding", controller.set_mode("sms_forwarding")["mode"])
        self.assertEqual("cellular", controller.set_mode("cellular")["mode"])
        helper_calls = [call for call in runner.calls if call[0].endswith("ufi103s-modemmanager")]
        self.assertEqual(
            [
                ["/usr/local/sbin/ufi103s-modemmanager", "disable"],
                ["/usr/local/sbin/ufi103s-modemmanager", "enable"],
            ],
            helper_calls,
        )

    def test_failed_wifi_connection_restores_previous_profile_and_redacts_password(self) -> None:
        old_uuid = "11111111-1111-1111-1111-111111111111"
        secret = "correct horse battery"

        def handle(arguments: list[str]) -> CommandResult:
            if arguments[0] == "/usr/bin/nmcli":
                if "device" in arguments and "status" in arguments:
                    return ok("wlan0:wifi\n")
                if "connection" in arguments and "show" in arguments and "--active" in arguments:
                    return ok(f"{old_uuid}:802-11-wireless:wlan0\n")
                if "connection" in arguments and "down" in arguments:
                    return ok()
                if "device" in arguments and "wifi" in arguments and "connect" in arguments:
                    return CommandResult(4, "", f"Error: bad password {secret}")
                if "connection" in arguments and "up" in arguments:
                    return ok()
            return CommandResult(2, "", "unexpected command")

        runner = FakeRunner(handle)
        controller = SystemController(runner=runner)
        with self.assertRaises(SystemControlError) as caught:
            controller.connect_wifi("Cafe:5G", secret)

        self.assertNotIn(secret, str(caught.exception))
        self.assertIn("***", str(caught.exception))
        restore_call = [call for call in runner.calls if "connection" in call and "up" in call]
        self.assertEqual(1, len(restore_call))
        self.assertIn(old_uuid, restore_call[0])
        self.assertIn((secret,), runner.secrets)

    def test_nmcli_unescapes_colons_in_ssids_before_deduplication(self) -> None:
        networks = SystemController._parse_networks(
            "*:Cafe\\:5G:81:WPA2\n:Cafe\\:5G:52:WPA2\n"
        )

        self.assertEqual(1, len(networks))
        self.assertEqual("Cafe:5G", networks[0]["ssid"])
        self.assertEqual(81, networks[0]["signal"])


if __name__ == "__main__":
    unittest.main()
