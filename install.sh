#!/usr/bin/env bash
set -euo pipefail

if (( EUID != 0 )); then
    echo '请用 root 或 sudo bash 运行。' >&2
    exit 1
fi

if [[ ! -r /etc/os-release ]]; then
    echo '无法检测操作系统。' >&2
    exit 1
fi
. /etc/os-release
if [[ ${ID:-} != debian || ! ${VERSION_ID:-} =~ ^(12|13)$ ]] || [[ ! -d /run/systemd/system ]]; then
    echo '需要运行 systemd 的 Debian 12 或 13。' >&2
    exit 1
fi

SOURCE=/var/lib/sing-box-reality/myproxy
ARCHIVE_URL=https://codeload.github.com/wyrain/MyProxy/tar.gz/refs/heads/main
STAGING=$(mktemp -d)
trap 'rm -rf "${STAGING}"' EXIT

download() {
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL --retry 2 --output "$2" "$1"
    elif command -v wget >/dev/null 2>&1; then
        wget -qO "$2" "$1"
    else
        apt-get update
        apt-get install -y --no-install-recommends ca-certificates curl
        curl -fsSL --retry 2 --output "$2" "$1"
    fi
}

download "${ARCHIVE_URL}" "${STAGING}/myproxy.tar.gz"
mkdir "${STAGING}/extract"
tar -xzf "${STAGING}/myproxy.tar.gz" -C "${STAGING}/extract"
ROOT=$(find "${STAGING}/extract" -mindepth 1 -maxdepth 1 -type d -print -quit)
if [[ -z ${ROOT} || ! -f ${ROOT}/sing-box-reality/install.sh ]]; then
    echo '下载的 MyProxy 压缩包结构不正确。' >&2
    exit 1
fi
install -d -m 700 "$(dirname "${SOURCE}")"
mkdir -p "${SOURCE}"
rm -rf "${SOURCE}/sing-box-reality"
cp -a "${ROOT}/sing-box-reality" "${SOURCE}/sing-box-reality"

exec bash "${SOURCE}/sing-box-reality/install.sh" "$@"
