#!/bin/sh
# 将 WebUI 安装到当前设备或已挂载的 rootfs；网络状态始终由系统服务提供。
set -eu

usage() {
    echo '用法：sudo ./install.sh [--root /已挂载/rootfs] [--reset-password]' >&2
}

root_dir=''
reset_password=0
while [ "$#" -gt 0 ]; do
    case "$1" in
        --root)
            [ "$#" -ge 2 ] || { usage; exit 2; }
            root_dir="$2"
            shift 2
            ;;
        --reset-password)
            reset_password=1
            shift
            ;;
        *)
            echo "未知参数：$1" >&2
            usage
            exit 2
            ;;
    esac
done

if [ "$(id -u)" -ne 0 ]; then
    echo '请使用 sudo 运行安装脚本。' >&2
    exit 1
fi
if [ -n "$root_dir" ] && [ ! -d "$root_dir" ]; then
    echo "rootfs 挂载目录不存在：$root_dir" >&2
    exit 1
fi

source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
target="/${root_dir#/}"
target="${target%/}"
package_dir="$target/usr/local/lib/ufi103s-webui"
package_module_dir="$package_dir/ufi103s_webui"
static_dir="$package_dir/static"
data_dir="$target/var/lib/ufi103s-webui"

install -d -m 0755 "$package_module_dir" "$static_dir"
install -m 0755 "$source_dir/server.py" "$package_dir/server.py"
for name in __init__.py auth.py system_control.py; do
    install -m 0644 "$source_dir/ufi103s_webui/$name" "$package_module_dir/$name"
done
for name in index.html base.css app.css app.js favicon.svg; do
    install -m 0644 "$source_dir/static/$name" "$static_dir/$name"
done

install -d -m 0700 "$data_dir"
if [ "$reset_password" -eq 1 ] || [ ! -f "$data_dir/data.json" ]; then
    install -m 0600 "$source_dir/data.json" "$data_dir/data.json"
else
    chmod 0600 "$data_dir/data.json"
fi

install -d -m 0755 "$target/etc/systemd/system"
install -m 0644 "$source_dir/ufi103s-webui.service" \
    "$target/etc/systemd/system/ufi103s-webui.service"
install -d -m 0755 "$target/etc/systemd/system/multi-user.target.wants"
ln -sfn /etc/systemd/system/ufi103s-webui.service \
    "$target/etc/systemd/system/multi-user.target.wants/ufi103s-webui.service"

if [ -z "$root_dir" ] || [ "$root_dir" = "/" ]; then
    systemctl daemon-reload
    systemctl enable ufi103s-webui.service
    systemctl restart ufi103s-webui.service
    systemctl --no-pager --full status ufi103s-webui.service
    echo 'WebUI 已启动：http://0.0.0.0:80（默认密码 1）'
else
    echo "WebUI 已离线安装到：$root_dir"
fi
