"""直接读取并操作 NetworkManager、ModemManager 与 systemd。"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from typing import Protocol, Sequence


class SystemControlError(RuntimeError):
    """系统网络操作失败时抛出，消息可直接展示给登录用户。"""


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str


class Runner(Protocol):
    def run(
        self,
        arguments: Sequence[str],
        timeout: int,
        secrets: Sequence[str] = (),
    ) -> CommandResult:
        """执行一条无 shell 的命令。"""


class CommandRunner:
    """仅以参数数组调用系统命令，避免 shell 注入和密码日志泄漏。"""

    def run(
        self,
        arguments: Sequence[str],
        timeout: int,
        secrets: Sequence[str] = (),
    ) -> CommandResult:
        environment = os.environ.copy()
        environment.update({"LANG": "C.UTF-8", "LC_ALL": "C"})
        try:
            completed = subprocess.run(
                list(arguments),
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                env=environment,
            )
            return CommandResult(
                completed.returncode,
                completed.stdout,
                completed.stderr,
            )
        except subprocess.TimeoutExpired as exc:
            return CommandResult(124, _decode(exc.stdout), _decode(exc.stderr))
        except OSError as exc:
            return CommandResult(127, "", str(exc))


def _decode(value: bytes | str | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _split_nmcli_fields(line: str) -> list[str]:
    """拆分 nmcli terse 输出，并还原冒号与反斜杠转义。"""
    fields: list[str] = []
    current: list[str] = []
    escaped = False
    for character in line:
        if escaped:
            current.append(character)
            escaped = False
        elif character == "\\":
            escaped = True
        elif character == ":":
            fields.append("".join(current))
            current = []
        else:
            current.append(character)
    if escaped:
        current.append("\\")
    fields.append("".join(current))
    return fields


def _error_detail(result: CommandResult, secrets: Sequence[str] = ()) -> str:
    message = (result.stderr or result.stdout).strip().splitlines()
    detail = message[-1] if message else f"退出码 {result.returncode}"
    for secret in secrets:
        if secret:
            detail = detail.replace(secret, "***")
    return detail[:240]


class SystemController:
    """WebUI 的唯一系统状态来源，不在应用目录复制任何网络状态。"""

    MASKED_UNIT_STATES = {"masked", "masked-runtime"}
    CONNECTED_STATES = {"active", "activating", "reloading"}

    def __init__(
        self,
        runner: Runner | None = None,
        nmcli: str = "/usr/bin/nmcli",
        systemctl: str = "/usr/bin/systemctl",
        modemmanager_helper: str = "/usr/local/sbin/ufi103s-modemmanager",
    ) -> None:
        self._runner = runner or CommandRunner()
        self._nmcli = nmcli
        self._systemctl = systemctl
        self._modemmanager_helper = modemmanager_helper

    def get_status(self, rescan_wifi: bool = False) -> dict[str, object]:
        modemmanager = self._unit_status("ModemManager.service")
        networkmanager = self._unit_status("NetworkManager.service")
        vocat = self._unit_status("vocat.service")
        wifi = self._wifi_status(rescan_wifi)
        return {
            "mode": self._derive_mode(modemmanager),
            "modemmanager": self._public_unit(modemmanager),
            "networkmanager": self._public_unit(networkmanager),
            "vocat": self._public_unit(vocat),
            "wifi": wifi,
        }

    def scan_wifi(self) -> dict[str, object]:
        device = self._find_wifi_device()
        if device is None:
            return {"device": None, "networks": [], "error": "NetworkManager 未发现 Wi-Fi 网卡"}
        result = self._run_wifi_list(device, rescan=True)
        if result.returncode != 0:
            return {
                "device": device,
                "networks": [],
                "error": f"扫描失败：{_error_detail(result)}",
            }
        return {"device": device, "networks": self._parse_networks(result.stdout), "error": None}

    def set_mode(self, requested_mode: str) -> dict[str, object]:
        if requested_mode == "sms_forwarding":
            result = self._runner.run(
                [self._modemmanager_helper, "disable"], timeout=30
            )
            if result.returncode != 0:
                raise SystemControlError(
                    f"无法进入短信转发模式：{_error_detail(result)}"
                )
        elif requested_mode == "cellular":
            self._stop_vocat_if_needed()
            result = self._runner.run(
                [self._modemmanager_helper, "enable"], timeout=30
            )
            if result.returncode != 0:
                raise SystemControlError(
                    f"无法恢复蜂窝上网模式：{_error_detail(result)}"
                )
        else:
            raise SystemControlError("不支持的模式")

        current_mode = self._derive_mode(self._unit_status("ModemManager.service"))
        if current_mode != requested_mode:
            raise SystemControlError("系统服务未进入目标模式，请查看设备日志后重试")
        return {"mode": current_mode}

    def connect_wifi(self, ssid: str, password: str) -> dict[str, object]:
        self._validate_ssid(ssid)
        self._validate_wifi_password(password)
        device = self._find_wifi_device()
        if device is None:
            raise SystemControlError("NetworkManager 未发现 Wi-Fi 网卡")

        previous_uuid = self._active_wifi_uuid(device)
        if previous_uuid:
            result = self._runner.run(
                [self._nmcli, "--wait", "15", "connection", "down", "uuid", previous_uuid],
                timeout=20,
            )
            if result.returncode != 0:
                raise SystemControlError(f"无法断开当前 Wi-Fi：{_error_detail(result)}")

        arguments = [
            self._nmcli,
            "--wait",
            "60",
            "device",
            "wifi",
            "connect",
            ssid,
        ]
        if password:
            arguments.extend(["password", password])
        arguments.extend(["ifname", device])
        secrets = (password,) if password else ()
        result = self._runner.run(arguments, timeout=70, secrets=secrets)
        if result.returncode != 0:
            restored = self._restore_previous_connection(previous_uuid, device)
            recovery_note = ""
            if previous_uuid and not restored:
                recovery_note = "；原 Wi-Fi 自动恢复失败，请通过 USB 重新配置"
            raise SystemControlError(
                f"连接失败：{_error_detail(result, secrets)}{recovery_note}"
            )

        active_uuid = self._active_wifi_uuid(device)
        warning = None
        if active_uuid:
            result = self._runner.run(
                [
                    self._nmcli,
                    "connection",
                    "modify",
                    "uuid",
                    active_uuid,
                    "connection.autoconnect",
                    "yes",
                    "connection.autoconnect-priority",
                    "100",
                ],
                timeout=15,
            )
            if result.returncode != 0:
                warning = "已连接，但未能设置开机自动连接优先顺序"
        else:
            warning = "已连接，但未查询到新的 NetworkManager 连接配置"
        return {"connected": True, "warning": warning}

    def _wifi_status(self, rescan: bool) -> dict[str, object]:
        device = self._find_wifi_device()
        if device is None:
            return {
                "device": None,
                "connected": False,
                "connection_type": None,
                "ssid": None,
                "ipv4_addresses": [],
                "networks": [],
                "error": "NetworkManager 未发现 Wi-Fi 网卡",
            }

        active_uuid = self._active_wifi_uuid(device)
        identity = self._wifi_connection_identity(active_uuid) if active_uuid else None
        ipv4_addresses = self._ipv4_addresses(device)
        networks_result = self._run_wifi_list(device, rescan=rescan)
        networks = (
            self._parse_networks(networks_result.stdout)
            if networks_result.returncode == 0
            else []
        )
        return {
            "device": device,
            "connected": bool(active_uuid),
            "connection_type": identity["mode"] if identity else None,
            "ssid": identity["ssid"] if identity else None,
            "ipv4_addresses": ipv4_addresses,
            "networks": networks,
            "error": (
                None
                if networks_result.returncode == 0
                else f"读取 Wi-Fi 列表失败：{_error_detail(networks_result)}"
            ),
        }

    def _unit_status(self, unit: str) -> dict[str, str]:
        result = self._runner.run(
            [
                self._systemctl,
                "show",
                unit,
                "--property=LoadState,ActiveState,UnitFileState",
                "--no-pager",
            ],
            timeout=8,
        )
        properties: dict[str, str] = {}
        if result.returncode == 0:
            for line in result.stdout.splitlines():
                key, separator, value = line.partition("=")
                if separator:
                    properties[key] = value
        return {
            "load_state": properties.get("LoadState", "unknown"),
            "active_state": properties.get("ActiveState", "unknown"),
            "unit_file_state": properties.get("UnitFileState", "unknown"),
            "error": "" if result.returncode == 0 else _error_detail(result),
        }

    def _derive_mode(self, modemmanager: dict[str, str]) -> str:
        active_state = modemmanager["active_state"]
        unit_file_state = modemmanager["unit_file_state"]
        if active_state in self.CONNECTED_STATES:
            return "cellular"
        if unit_file_state in self.MASKED_UNIT_STATES:
            return "sms_forwarding"
        return "unknown"

    @staticmethod
    def _public_unit(status: dict[str, str]) -> dict[str, object]:
        return {
            "load_state": status["load_state"],
            "active_state": status["active_state"],
            "unit_file_state": status["unit_file_state"],
            "available": status["load_state"] != "not-found",
        }

    def _stop_vocat_if_needed(self) -> None:
        vocat = self._unit_status("vocat.service")
        if vocat["active_state"] in {"active", "activating", "reloading"}:
            result = self._runner.run(
                [self._systemctl, "stop", "vocat.service"], timeout=20
            )
            if result.returncode != 0:
                raise SystemControlError(
                    f"无法停止 VoCat，未恢复蜂窝上网：{_error_detail(result)}"
                )

    def _find_wifi_device(self) -> str | None:
        result = self._runner.run(
            [self._nmcli, "--terse", "--fields", "DEVICE,TYPE", "device", "status"],
            timeout=8,
        )
        if result.returncode != 0:
            return None
        for line in result.stdout.splitlines():
            fields = _split_nmcli_fields(line)
            if len(fields) >= 2 and fields[1] == "wifi":
                return fields[0]
        return None

    def _active_wifi_uuid(self, device: str) -> str | None:
        result = self._runner.run(
            [
                self._nmcli,
                "--terse",
                "--fields",
                "UUID,TYPE,DEVICE",
                "connection",
                "show",
                "--active",
            ],
            timeout=8,
        )
        if result.returncode != 0:
            return None
        for line in result.stdout.splitlines():
            fields = _split_nmcli_fields(line)
            if (
                len(fields) >= 3
                and fields[2] == device
                and fields[1].startswith("802-11-wireless")
            ):
                return fields[0]
        return None

    def _wifi_connection_identity(self, uuid: str) -> dict[str, str]:
        result = self._runner.run(
            [
                self._nmcli,
                "--terse",
                "--fields",
                "802-11-wireless.mode,802-11-wireless.ssid",
                "connection",
                "show",
                "uuid",
                uuid,
            ],
            timeout=8,
        )
        values: dict[str, str] = {}
        if result.returncode == 0:
            for line in result.stdout.splitlines():
                key, separator, value = line.partition(":")
                if separator:
                    values[key] = value
        mode = values.get("802-11-wireless.mode", "infrastructure")
        return {
            "mode": "hotspot" if mode == "ap" else "client",
            "ssid": values.get("802-11-wireless.ssid", ""),
        }

    def _ipv4_addresses(self, device: str) -> list[str]:
        result = self._runner.run(
            [
                self._nmcli,
                "--terse",
                "--fields",
                "IP4.ADDRESS",
                "device",
                "show",
                device,
            ],
            timeout=8,
        )
        if result.returncode != 0:
            return []
        addresses: list[str] = []
        for line in result.stdout.splitlines():
            key, separator, value = line.partition(":")
            if separator and key.startswith("IP4.ADDRESS") and value:
                addresses.append(value)
        return addresses

    def _run_wifi_list(self, device: str, rescan: bool) -> CommandResult:
        arguments = [
            self._nmcli,
            "--wait",
            "20" if rescan else "5",
            "--terse",
            "--fields",
            "IN-USE,SSID,SIGNAL,SECURITY",
            "device",
            "wifi",
            "list",
            "ifname",
            device,
            "--rescan",
            "yes" if rescan else "no",
        ]
        return self._runner.run(arguments, timeout=25 if rescan else 10)

    @staticmethod
    def _parse_networks(output: str) -> list[dict[str, object]]:
        strongest: dict[str, dict[str, object]] = {}
        for line in output.splitlines():
            fields = _split_nmcli_fields(line)
            if len(fields) < 4:
                continue
            ssid = fields[1]
            if not ssid:
                continue
            try:
                signal = max(0, min(100, int(fields[2])))
            except ValueError:
                signal = 0
            security = fields[3].strip()
            if security in {"", "--"}:
                security = "开放"
            unsupported_security = bool(
                re.search(r"(?:802\.1X|WPA(?:2)?-EAP|\bWEP\b)", security)
            )
            candidate: dict[str, object] = {
                "ssid": ssid,
                "signal": signal,
                "security": security,
                "in_use": fields[0].strip() == "*",
                "supported": not unsupported_security,
            }
            previous = strongest.get(ssid)
            if previous is None or int(candidate["signal"]) > int(previous["signal"]):
                if previous is not None:
                    candidate["in_use"] = bool(candidate["in_use"] or previous["in_use"])
                strongest[ssid] = candidate
            elif fields[0].strip() == "*":
                previous["in_use"] = True
        return sorted(
            strongest.values(),
            key=lambda item: (
                not bool(item["in_use"]),
                -int(item["signal"]),
                str(item["ssid"]).casefold(),
            ),
        )

    def _restore_previous_connection(self, uuid: str | None, device: str) -> bool:
        if not uuid:
            return True
        result = self._runner.run(
            [self._nmcli, "--wait", "20", "connection", "up", "uuid", uuid, "ifname", device],
            timeout=25,
        )
        return result.returncode == 0

    @staticmethod
    def _validate_ssid(ssid: str) -> None:
        if not ssid:
            raise SystemControlError("请选择 Wi-Fi")
        if ssid.startswith("-"):
            raise SystemControlError("当前页面不支持以 - 开头的 Wi-Fi 名称")
        encoded = ssid.encode("utf-8")
        if len(encoded) > 32:
            raise SystemControlError("Wi-Fi 名称超过 32 字节限制")
        if any(ord(character) < 32 or ord(character) == 127 for character in ssid):
            raise SystemControlError("Wi-Fi 名称包含控制字符")

    @staticmethod
    def _validate_wifi_password(password: str) -> None:
        if not password:
            return
        encoded = password.encode("utf-8")
        is_hex_psk = len(encoded) == 64 and bool(re.fullmatch(r"[0-9A-Fa-f]{64}", password))
        if not is_hex_psk and not 8 <= len(encoded) <= 63:
            raise SystemControlError("Wi-Fi 密码需为 8–63 个字符，或 64 位十六进制密钥")
        if any(ord(character) < 32 or ord(character) == 127 for character in password):
            raise SystemControlError("Wi-Fi 密码包含控制字符")
