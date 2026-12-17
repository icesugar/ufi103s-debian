# UFI103S WebUI 使用与安全说明

WebUI 是运行在设备上的零第三方依赖 Python 服务，默认监听 `0.0.0.0:80`，由 `ufi103s-webui.service` 在开机时启动。

## 1. 部署

### 已有 Debian 12 设备

在仓库根目录执行：

```bash
./scripts/deploy-webui.sh user@192.168.68.1
```

脚本通过 SSH 上传 `assets/webui`，随后在设备上执行 `sudo install.sh`。首次部署与重复部署都不会覆盖已有 `data.json` 密码。

完成后访问：

- USB：`http://192.168.68.1`
- 默认 Wi-Fi 热点：`http://10.42.0.1`

默认登录密码为 `1`。登录后请在“WebUI 密码”区域立即修改。

### 新构建的 rootfs

`tools/build-debian12-rootfs.sh` 会自动调用 `assets/webui/install.sh`，并把 WebUI 服务和默认密码写入 rootfs。因此通过该脚本生成的后续 rootfs 无需再执行远程部署。

## 2. 功能

### 工作模式

- **蜂窝上网**：恢复并启动 ModemManager，由 ModemManager 与 NetworkManager 管理 4G 数据连接。
- **短信转发**：停止并屏蔽 ModemManager，释放 AT/QMI 串口供 VoCat 独占。

WebUI 不安装、不启动也不停止普通后台进程形态的 VoCat。切回蜂窝上网时，页面只会停止名为 `vocat.service` 的服务（如果它存在且正在运行），然后恢复 ModemManager；手动启动的 VoCat 需要先自行退出，否则 ModemManager 可能无法使用串口。

### Wi-Fi 客户端

页面直接调用 NetworkManager 扫描附近 Wi-Fi，可选择 WPA/WPA2/WPA3 个人网络并输入密码。企业认证、WEP 等其他类型会显示但不可选择。

连接前页面会暂时断开当前热点或客户端连接；连接失败时自动恢复原连接。成功后新配置会由 NetworkManager 保存并设置为自动连接优先。请优先通过 USB 地址操作，因为替换当前访问热点时浏览器连接会立即中断。

连接外部路由器后，设备通常会从路由器获得新地址。USB 网关 `192.168.68.1` 不受影响，可通过 USB 查看新 IPv4 地址或继续管理设备。

## 3. 状态与持久化边界

WebUI 不保存“上次选择的模式”或“上次连接的 Wi-Fi”。所有网络状态都从系统实时读取：

| 页面信息 | 唯一状态来源 |
| :--- | :--- |
| 蜂窝/短信模式 | systemd 中 `ModemManager.service` 的 active、masked 状态 |
| Wi-Fi 当前连接 | NetworkManager 的活动连接、无线模式与 IPv4 地址 |
| 附近 Wi-Fi | NetworkManager 的 Wi-Fi 扫描结果 |

因此，在 SSH 中执行 `sudo ufi103s-modemmanager disable`、`nmcli connection up ...` 或 `nmtui` 后，刷新 WebUI 即可看到系统真实状态，不会出现页面缓存与命令行结果互相矛盾。

WebUI 应用自身唯一持久化的文件是：

```text
/var/lib/ufi103s-webui/data.json
```

文件内容按需求以明文保存，并且只包含登录密码：

```json
{"password":"已设置的密码"}
```

目录权限为 `0700`，文件权限为 `0600`。会话、登录限流和当前选择都只保存在内存中，服务重启后清空。

NetworkManager 在连接外部 Wi-Fi 时会按其自身机制创建系统连接配置，并保存 WPA 密钥以便开机连接。这份配置属于 NetworkManager 的权威系统状态，不是 WebUI 的状态副本；可在命令行用 `nmcli` 查看或修改，WebUI 会立即反映结果。

## 4. 安全说明

该服务按需求使用 HTTP 并监听所有 IPv4 接口，没有 TLS。默认密码 `1` 与明文密码文件都是公开、弱保护配置，因此必须遵守以下边界：

- 只通过 USB 或受信任的局域网访问，不要把 80 端口映射到公网。
- 首次登录后立即修改 WebUI 密码；该密码与 SSH、`sudo` 密码相互独立。
- 不要把 `data.json` 当作安全密钥库；能够读取 root 文件或备份镜像的人可以直接看到密码。
- 蜂窝接口上的公网入站流量不要转发到本机 80 端口。

服务只保留绑定 80 端口所需的 `CAP_NET_BIND_SERVICE`，并使用 systemd 文件系统保护；网络变更通过无 shell 的参数数组调用 `systemctl` 和 `nmcli`。HTTP 接口包含会话 Cookie、CSRF 校验、同源校验、登录失败限流和 CSP。

## 5. 运维

查看服务状态和日志：

```bash
systemctl status ufi103s-webui
journalctl -u ufi103s-webui -n 100 --no-pager
```

重新安装并保留密码：

```bash
sudo ./assets/webui/install.sh
```

如果忘记 WebUI 密码，可在设备仓库副本中执行以下命令，把密码恢复为公开默认值 `1` 并重启服务：

```bash
sudo ./assets/webui/install.sh --reset-password
```

服务本身运行在 `0.0.0.0:80`；如需临时改变监听地址或端口，可设置 `UFI103S_WEBUI_HOST`、`UFI103S_WEBUI_PORT`，或通过 systemd drop-in 配置环境变量。生产安装默认值不需要修改。
