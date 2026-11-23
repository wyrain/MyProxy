#!/usr/bin/env bash
set -euo pipefail

if [[ ${1:-} == --help || ${1:-} == -h ]]; then
    exec python3 "$(dirname -- "${BASH_SOURCE[0]}")/manage.py" install --help
fi
if (( EUID != 0 )); then
    echo '请用 sudo bash ./install.sh 运行安装。' >&2
    exit 1
fi

. /etc/os-release
if [[ ${ID:-} != debian || ! ${VERSION_ID:-} =~ ^(12|13)$ ]] || [[ ! -d /run/systemd/system ]]; then
    echo '需要运行 systemd 的 Debian 12 或 13。' >&2
    exit 1
fi
if ! command -v python3 >/dev/null; then
    apt-get update
    apt-get install -y python3
fi
exec python3 "$(dirname -- "${BASH_SOURCE[0]}")/manage.py" install "$@"
