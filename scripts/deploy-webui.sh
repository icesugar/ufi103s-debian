#!/usr/bin/env bash
# 将本仓库的 WebUI 资产传到设备；重复部署只更新程序，保留已有登录密码。
set -Eeuo pipefail

usage() {
    cat <<'EOF'
用法：
  ./scripts/deploy-webui.sh [user@host]

默认目标：user@192.168.68.1（USB 网关）。可通过 SSH 配置提供密钥，脚本会提示输入设备密码。
EOF
}

if (($# > 1)); then
    usage >&2
    exit 2
fi

target="${1:-user@192.168.68.1}"
if [[ ! "$target" =~ ^[A-Za-z0-9._-]+@[A-Za-z0-9.:\[\]-]+$ ]]; then
    echo "目标地址格式无效：$target" >&2
    exit 2
fi

for command_name in ssh tar; do
    if ! command -v "$command_name" >/dev/null 2>&1; then
        echo "缺少命令：$command_name" >&2
        exit 1
    fi
done

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
repo_dir="$(cd -- "$script_dir/.." && pwd)"
assets_dir="$repo_dir/assets/webui"
if [[ ! -r "$assets_dir/install.sh" || ! -r "$assets_dir/server.py" ]]; then
    echo "WebUI 资产不完整：$assets_dir" >&2
    exit 1
fi

remote_dir="$(ssh -o ConnectTimeout=10 "$target" 'mktemp -d /tmp/ufi103s-webui.XXXXXX')"
if [[ ! "$remote_dir" =~ ^/tmp/ufi103s-webui\.[A-Za-z0-9]+$ ]]; then
    echo "设备返回了意外的临时目录：$remote_dir" >&2
    exit 1
fi

cleanup() {
    # 只清理本脚本在设备 /tmp 下创建并严格校验过名称的目录。
    ssh -o ConnectTimeout=5 "$target" "rm -rf -- '$remote_dir'" >/dev/null 2>&1 || true
}
trap cleanup EXIT

echo "上传 WebUI 到 $target……"
tar -C "$assets_dir/.." -czf - webui | \
    ssh "$target" "tar -xzf - -C '$remote_dir'"
echo "安装并启动 WebUI……"
ssh -t "$target" "sudo '$remote_dir/webui/install.sh'"

echo "部署完成。USB 地址：http://192.168.68.1（默认密码 1；已有密码会保留）"
