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

ARCHIVE_URL=https://codeload.github.com/wyrain/MyProxy/tar.gz/refs/heads/main
STAGING=$(mktemp -d)
trap 'rm -rf -- "${STAGING}"' EXIT

download() {
    if command -v curl >/dev/null 2>&1; then
        curl -qfsSL --proto '=https' --proto-redir '=https' --retry 2 --output "$2" "$1"
    elif command -v wget >/dev/null 2>&1; then
        wget --https-only -qO "$2" "$1"
    else
        apt-get update
        apt-get install -y --no-install-recommends ca-certificates curl
        curl -qfsSL --proto '=https' --proto-redir '=https' --retry 2 --output "$2" "$1"
    fi
}

ARCHIVE="${STAGING}/myproxy.tar.gz"
download "${ARCHIVE_URL}" "${ARCHIVE}"
tar -xzf "${ARCHIVE}" -C "${STAGING}" --no-same-owner --no-same-permissions -- MyProxy-main/sing-box-reality
REVISION=$(sha256sum -- "${ARCHIVE}")
MYPROXY_SOURCE_REVISION="${REVISION%% *}" bash "${STAGING}/MyProxy-main/sing-box-reality/install.sh" "$@"
