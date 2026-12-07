import argparse
import base64
from contextlib import contextmanager
import fcntl
import grp
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import platform
import pwd
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from urllib.parse import quote, urlencode
import uuid


CORE_VERSION = "1.14.4"
CORE_HASHES = {
    "x86_64": ("amd64", "699a1b510aa4396b2176d32d1181920399ebf1e267835da6f3b598d0f7c24968"),
    "aarch64": ("arm64", "436441f76ee2f7fe21b5b2d426d3cb261a480455a704865789ad533e4273ec26"),
}
ACME_VERSION = "3.1.7"
ACME_HASH = "35bf6b947478666be137f938f77c5089954f120798220e6fff390949c5ea5692"
CN_RULE_SOURCE = (
    "https://raw.githubusercontent.com/MetaCubeX/meta-rules-dat/"
    "12381b9cde2576c8b0bd43bb09af463ec7a75d12/geo"
)
CN_RULE_HASHES = {
    "geosite": "0e8a3bf62266fedd8b4dd7c11bb0bfb16ae34e86728b747179411e0dfbdcf1cb",
    "geoip": "ad50a548317f437035735ea9aa117ff5c54f51124d9565a14629c7c0a34db918",
}
GEOIP_UPDATE_URL = "https://raw.githubusercontent.com/MetaCubeX/meta-rules-dat/sing/geo/geoip/cn.srs"
FLOW = "xtls-rprx-vision"
SS_METHOD = "chacha20-ietf-poly1305"
SS_FIREWALL_TABLE = "sing_box_reality_ss"
SS_EGRESS_MARK = 0x53530000
FALLBACK_PORT = 8443
NAME = "sing-box-reality"
SERVICE = NAME + ".service"
RENEW_SERVICE = NAME + "-renew.service"
TIMER = NAME + "-renew.timer"
GEOIP_SERVICE = NAME + "-geoip.service"
GEOIP_TIMER = NAME + "-geoip.timer"
APP = Path("/usr/local/lib") / NAME
CORE = APP / "sing-box"
ACME = APP / "acme.sh"
ENTRY = Path("/usr/local/bin/sing-box-manage")
SHORT_ENTRY = ENTRY.with_name("sbm")
LAUNCHER = f'#!/bin/sh\nexec /usr/bin/python3 "{APP}/manage.py" "$@"\n'
CONFIG = Path("/etc") / NAME / "config.json"
DATA = Path("/var/lib") / NAME
STATE = DATA / "state.json"
GEOIP_DIGEST = DATA / "geoip-cn.sha256"
SOURCE = DATA / "myproxy"
SOURCE_URL = "git@github.com:wyrain/MyProxy.git"
SOURCE_REVISION = DATA / "source-revision"
ACME_HOME = DATA / "acme"
WEB = Path("/var/www") / NAME
WEB_CONF = Path("/etc/nginx/conf.d") / (NAME + ".conf")
SYSTEMD = Path("/etc/systemd/system")
BBR_CONF = Path("/etc/sysctl.d/90-sing-box-reality-bbr.conf")
BBR_MODULES = Path("/etc/modules-load.d") / (NAME + ".conf")
MARKER = "OPEN COUNTRY"


class Error(Exception):
    pass


def run(*args, capture=False, check=True, timeout=30, **kwargs):
    return subprocess.run(
        args, encoding="utf-8", errors="replace", check=check, timeout=timeout,
        capture_output=capture, **kwargs
    )


def systemctl(*args, **kwargs):
    return run("systemctl", *args, **kwargs)


def is_active(unit):
    return systemctl("is-active", "--quiet", unit, check=False).returncode == 0


def is_enabled(unit):
    return systemctl("is-enabled", "--quiet", unit, check=False).returncode == 0


def write_file(path, data, mode=0o600, gid=0):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as staged:
        temp = Path(staged.name)
        try:
            staged.write(data.encode() if isinstance(data, str) else data)
            os.fchmod(staged.fileno(), mode)
            os.fchown(staged.fileno(), 0, gid)
            staged.flush()
            os.fsync(staged.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def write_json(path, value, mode=0o600, gid=0):
    write_file(path, json.dumps(value, indent=2) + "\n", mode, gid)


def replace_directory(source, target, public=False):
    with tempfile.TemporaryDirectory(prefix="site-", dir=target.parent) as staging:
        staged = Path(staging) / "new"
        previous = Path(staging) / "previous"
        shutil.copytree(source, staged)
        if public:
            staged.chmod(0o755)
            for item in staged.rglob("*"):
                item.chmod(0o755 if item.is_dir() else 0o644)
        try:
            if target.exists():
                target.replace(previous)
            staged.replace(target)
        except BaseException:
            if previous.exists() and not target.exists():
                previous.replace(target)
            raise


def remove_managed_path(path):
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def get_state():
    if not STATE.is_file():
        raise Error("请先运行 install.sh 完成部署。")
    return json.loads(STATE.read_text())


@contextmanager
def lock(name="lock"):
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = DATA.stat()
    if DATA.is_symlink() or info.st_uid != 0 or info.st_mode & 0o077:
        raise Error(f"{DATA} 必须是 root 专用的目录。")
    with (DATA / name).open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def rollback_services(saved_services):
    systemctl("daemon-reload")
    failures = []
    for unit, active, enabled in saved_services:
        try:
            if enabled:
                systemctl("enable", unit)
            elif is_enabled(unit):
                systemctl("disable", unit)
            if active:
                action = "reload-or-restart" if unit == "nginx.service" else "restart"
                systemctl(action, unit)
            else:
                systemctl("stop", unit, check=False, capture=True)
        except subprocess.SubprocessError:
            failures.append(unit)
    if failures:
        raise Error("无法恢复服务 " + "，".join(failures))


@contextmanager
def deployment(files, units):
    saved_files = {}
    saved_services = [(unit, is_active(unit), is_enabled(unit)) for unit in units]
    with tempfile.TemporaryDirectory(prefix="restore-", dir=DATA) as staging:
        for index, path in enumerate(files):
            if path.is_symlink():
                raise Error(f"部署路径不能是符号链接。{path}")
            if path.exists():
                backup = Path(staging) / str(index)
                if path.is_dir():
                    shutil.copytree(path, backup)
                else:
                    shutil.copy2(path, backup)
                saved_files[path] = (backup, path.stat())
            else:
                saved_files[path] = None
        try:
            yield
        except BaseException:
            failed = []
            for unit, was_active, _ in saved_services:
                if not was_active or unit == SERVICE:
                    try:
                        systemctl("stop", unit, check=False, capture=True)
                    except (OSError, subprocess.SubprocessError):
                        failed.append(f"停止 {unit}")
            for path, saved in saved_files.items():
                try:
                    if saved is None:
                        remove_managed_path(path)
                    else:
                        backup, stat = saved
                        if backup.is_dir():
                            replace_directory(backup, path)
                        else:
                            write_file(path, backup.read_bytes(), stat.st_mode & 0o777, stat.st_gid)
                except OSError:
                    failed.append(str(path))
            try:
                rollback_services(saved_services)
            except (Error, OSError, subprocess.SubprocessError) as exc:
                failed.append(str(exc))
            if failed:
                print("以下回滚步骤失败，需检查服务状态。 " + "，".join(failed), file=sys.stderr)
            else:
                print("已恢复变更前的配置。", file=sys.stderr)
            raise


def normalize_domain(value):
    domain = value.strip().lower()
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    if len(domain) > 253 or not re.fullmatch(rf"(?:{label}\.)+{label}", domain):
        raise Error("请输入已配置纯 DNS 解析的 ASCII 子域名。")
    return domain


def normalize_country_code(value):
    code = value.strip()
    if not re.fullmatch(r"[A-Za-z]{2}", code):
        raise Error("请输入两位国家或地区代码，例如 US。")
    return code.upper()


def validate_ip(value):
    addr = ipaddress.IPv4Address(value)
    if not addr.is_global or addr.is_multicast or addr.is_reserved:
        raise Error("请输入 VPS 的公网 IPv4 地址。")
    return value


def validate_email(value):
    if not re.fullmatch(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", value):
        raise Error("请输入有效的 ACME 注册邮箱。")
    return value


def validate_port(value, shadow=False):
    port = int(value)
    if not 1 <= port <= 65535 or port in (80, FALLBACK_PORT) or (shadow and port < 1024):
        raise Error("端口不可用。80 和 8443 为保留端口，Shadowsocks 使用 1024 以上端口。")
    return port


def validate_dns(domain, ipv4):
    answers = {}
    for record in ("A", "AAAA", "CNAME"):
        result = run("dig", "+short", "+tries=2", "+time=4", domain + ".", record, capture=True)
        answers[record] = set(result.stdout.splitlines())
    if answers["A"] != {ipv4} or answers["AAAA"] or answers["CNAME"]:
        raise Error(f"{domain} 需要一条直指 {ipv4} 的 A 记录，请检查 DNS 生效和代理模式。")


def listener(protocol, port):
    flags = "-Hlnpt" if protocol == "TCP" else "-Hlnpu"
    return run("ss", flags, f"sport = :{port}", capture=True).stdout.splitlines()


def require_port(protocol, port, owner=None, pid=None):
    rows = listener(protocol, port)
    if owner is not None:
        rows = [row for row in rows if f'("{owner}",' not in row]
    if pid:
        rows = [row for row in rows if f"pid={pid}," not in row]
    if rows:
        raise Error(f"{protocol} {port} 已被占用。请先调整现有服务或选用其他端口。\n" + "\n".join(rows))


def check_ports(state, previous):
    pid = systemctl("show", "-p", "MainPID", "--value", SERVICE, check=False, capture=True).stdout.strip()
    service_pid = pid if previous and pid != "0" else None
    require_port("TCP", 80, owner="nginx")
    require_port("TCP", FALLBACK_PORT, owner="nginx" if previous else None)
    require_port("TCP", state["port"], pid=service_pid)
    if state["ss_enabled"]:
        if state["ss_port"] == state["port"]:
            raise Error("Shadowsocks 与 VLESS 需使用独立端口。")
        require_port("TCP", state["ss_port"], pid=service_pid)
        require_port("UDP", state["ss_port"], pid=service_pid)


def download(url, digest, output):
    run("curl", "-q", "--fail", "--silent", "--show-error", "--location", "--retry", "2",
        "--proto", "=https", "--proto-redir", "=https", "--output", output, url, timeout=240)
    with output.open("rb") as payload:
        actual = hashlib.file_digest(payload, "sha256").hexdigest()
    if digest is not None and actual != digest:
        raise Error(f"下载校验失败，实际 SHA-256 为 {actual}。")
    return actual


def cn_rule_path(kind):
    return APP / f"{kind}-cn.srs"


def ss_guard_port(state):
    if state["ss_enabled"] and state.get("ss_non_cn_only", True):
        return state["ss_port"]
    return None


def uses_cn_rules(state):
    return state.get("block_cn_egress", True) or ss_guard_port(state) is not None


def fetch_cn_rules(state):
    if not uses_cn_rules(state):
        return {}
    updates = {}
    with tempfile.TemporaryDirectory(prefix="region-rules-", dir=DATA) as staging:
        for kind, digest in CN_RULE_HASHES.items():
            target = cn_rule_path(kind)
            if target.is_file():
                actual = hashlib.sha256(target.read_bytes()).hexdigest()
                if actual == digest or (kind == "geoip" and GEOIP_DIGEST.is_file()
                                        and actual == GEOIP_DIGEST.read_text().strip()):
                    continue
            candidate = Path(staging) / target.name
            print(f"正在获取 {target.name} 并校验 SHA-256。")
            download(f"{CN_RULE_SOURCE}/{kind}/cn.srs", digest, candidate)
            updates[target] = candidate.read_bytes()
    return updates


def install_runtime(source, staging):
    platform_key = platform.machine()
    if platform_key not in CORE_HASHES:
        raise Error(f"暂不支持 {platform_key} 架构。")
    arch, digest = CORE_HASHES[platform_key]
    filename = f"sing-box-{CORE_VERSION}-linux-{arch}"
    archive = staging / "sing-box.tar.gz"
    url = f"https://github.com/SagerNet/sing-box/releases/download/v{CORE_VERSION}/{filename}.tar.gz"
    installed_version = ""
    if CORE.is_file():
        installed_version = run(CORE, "version", capture=True, check=False).stdout.partition("\n")[0]
    if installed_version != f"sing-box version {CORE_VERSION}":
        download(url, digest, archive)
        with tarfile.open(archive) as package:
            with package.extractfile(f"{filename}/sing-box") as binary:
                write_file(CORE, binary.read(), 0o755)
    acme_url = f"https://raw.githubusercontent.com/acmesh-official/acme.sh/{ACME_VERSION}/acme.sh"
    if not ACME.is_file() or hashlib.sha256(ACME.read_bytes()).hexdigest() != ACME_HASH:
        download(acme_url, ACME_HASH, staging / "acme.sh")
        write_file(ACME, (staging / "acme.sh").read_bytes(), 0o755)
    write_file(APP / "manage.py", Path(__file__).read_bytes(), 0o644)
    for entry in (SHORT_ENTRY, ENTRY):
        write_file(entry, LAUNCHER, 0o755)
    replace_directory(source / "site", WEB / "site", public=True)


def create_vless_identity():
    result = run(CORE, "generate", "reality-keypair", capture=True).stdout
    keys = dict(re.findall(r"(?im)^(private|public)[ _-]?key\s*:\s*([A-Za-z0-9_-]+)\s*$", result))
    keys = {key.lower(): value for key, value in keys.items()}
    if set(keys) != {"private", "public"} or any(len(value) != 43 for value in keys.values()):
        raise Error("无法读取 sing-box 生成的 REALITY 密钥。")
    return {
        "uuid": str(uuid.uuid4()),
        "private_key": keys["private"],
        "public_key": keys["public"],
        "short_id": secrets.token_hex(4),
    }


def core_config(state):
    inbounds = [{
        "type": "vless", "tag": "vless", "listen": "0.0.0.0", "listen_port": state["port"],
        "users": [{"uuid": state["uuid"], "flow": FLOW}],
        "tls": {
            "enabled": True, "server_name": state["domain"],
            "reality": {
                "enabled": True, "private_key": state["private_key"], "short_id": [state["short_id"]],
                "handshake": {"server": "127.0.0.1", "server_port": FALLBACK_PORT},
            },
        },
    }]
    if state["ss_enabled"]:
        inbounds.append({
            "type": "shadowsocks", "tag": "shadowsocks", "listen": "0.0.0.0",
            "listen_port": state["ss_port"], "method": SS_METHOD, "password": state["ss_password"],
        })
    config = {"log": {"level": "warn", "timestamp": True}, "inbounds": inbounds,
              "outbounds": [{"type": "direct", "tag": "direct"}]}
    guard_ss = ss_guard_port(state) is not None
    block_all = state.get("block_cn_egress", True)
    if block_all or guard_ss:
        proxies = [inbound["tag"] for inbound in inbounds
                   if block_all or inbound["tag"] == "shadowsocks"]
        config["dns"] = {"servers": [{"type": "local", "tag": "system-dns"}]}
        config["route"] = {
            "rule_set": [
                {"type": "local", "format": "binary", "tag": f"{kind}-cn", "path": str(cn_rule_path(kind))}
                for kind in CN_RULE_HASHES
            ],
            "rules": [
                {"inbound": proxies, "rule_set": "geosite-cn", "action": "reject"},
                {"inbound": proxies, "action": "resolve", "server": "system-dns"},
                {"inbound": proxies, "rule_set": "geoip-cn", "action": "reject"},
            ],
        }
    if guard_ss:
        config["outbounds"].append({
            "type": "direct", "tag": "ss-direct", "routing_mark": SS_EGRESS_MARK,
        })
        config["route"]["rules"].insert(0, {
            "inbound": "shadowsocks", "rule_set": "geoip-cn",
            "rule_set_ip_cidr_match_source": True, "action": "reject",
        })
        config["route"]["rules"].append({
            "inbound": "shadowsocks", "action": "route", "outbound": "ss-direct",
        })
    return config


def node_link(state, protocol):
    domain = state["domain"]
    country = state.get("country_code")
    flag = "".join(chr(0x1F1E6 + ord(letter) - ord("A")) for letter in country) if country else "🌐"
    suffix = "vless" if protocol == "vless" else "ss"
    name = quote(f"{flag} {domain.partition('.')[0]}-{suffix}")
    if protocol == "vless":
        query = urlencode({
            "type": "tcp", "encryption": "none", "security": "reality", "sni": domain,
            "fp": "chrome", "pbk": state["public_key"], "sid": state["short_id"], "flow": FLOW,
        })
        return f'vless://{state["uuid"]}@{domain}:{state["port"]}?{query}#{name}'
    if not state["ss_enabled"]:
        raise Error("Shadowsocks 尚未启用。")
    user = base64.urlsafe_b64encode(f'{SS_METHOD}:{state["ss_password"]}'.encode()).decode().rstrip("=")
    return f'ss://{user}@{domain}:{state["ss_port"]}#{name}'


def cert_paths(domain):
    directory = DATA / "certs" / domain
    return directory / "fullchain.pem", directory / "privkey.pem"


def render_web(state, tls, pending=None):
    domain = state["domain"]
    authority = domain if state["port"] == 443 else f'{domain}:{state["port"]}'
    names = " ".join(dict.fromkeys([domain, pending] if pending else [domain]))
    config = f"""
server {{
    listen 0.0.0.0:80;
    server_name {names};
    location ^~ /.well-known/acme-challenge/ {{
        root {WEB}/acme;
        default_type text/plain;
        try_files $uri =404;
    }}
    location / {{ return 301 https://{authority}$request_uri; }}
}}
"""
    if tls:
        cert, key = cert_paths(domain)
        config += f"""
server {{
    listen 127.0.0.1:{FALLBACK_PORT} ssl http2 default_server;
    server_name {domain};
    ssl_certificate {cert};
    ssl_certificate_key {key};
    ssl_protocols TLSv1.3;
    ssl_ecdh_curve X25519:prime256v1;
    root {WEB}/site;
    index index.html;
    location / {{ try_files $uri $uri/ =404; }}
}}
"""
    return config


def reload_web():
    run("nginx", "-t")
    systemctl("reload-or-restart", "nginx.service")


def acme(*args):
    return run(
        ACME, "--home", ACME_HOME, "--config-home", ACME_HOME, *args,
        check=False, timeout=300
    )


def certificate_ready(domain):
    cert, key = cert_paths(domain)
    return cert.is_file() and key.is_file() and run(
        "openssl", "x509", "-in", cert, "-noout", "-checkend", "3600", capture=True, check=False
    ).returncode == 0


def issue_certificate(state):
    domain = state["domain"]
    if certificate_ready(domain):
        return
    ACME_HOME.mkdir(mode=0o700, exist_ok=True)
    issued = acme("--issue", "--server", "letsencrypt", "--accountemail", state["email"],
                  "--keylength", "ec-256", "-d", domain, "--webroot", WEB / "acme")
    if issued.returncode not in (0, 2):
        raise Error("ACME 签发失败，请检查公网 TCP 80、DNS 和域名证书签发限制。")
    cert, key = cert_paths(domain)
    cert.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    for path in (cert, key):
        path.touch(mode=0o600, exist_ok=True)
    installed = acme("--install-cert", "--ecc", "-d", domain, "--fullchain-file", cert,
                     "--key-file", key, "--reloadcmd", "systemctl reload nginx.service")
    if installed.returncode or not certificate_ready(domain):
        raise Error("未能安装有效的域名证书。")


def renew_certificate(state):
    result = acme("--renew", "--ecc", "-d", state["domain"])
    if result.returncode not in (0, 2):
        raise Error("续期检查失败，请查看 ACME 输出以及 Nginx 的运行状态。")


def require_ss_firewall(state):
    if ss_guard_port(state) is not None and shutil.which("nft") is None:
        raise Error("Shadowsocks 大陆限制需要 nft 命令。请先安装 Debian 的 nftables 软件包。")


def render_ss_firewall(port, uid, prefixes):
    sets = []
    for version in (4, 6):
        family = ipaddress.IPv4Network if version == 4 else ipaddress.IPv6Network
        networks = [network for network in prefixes if isinstance(network, family)]
        if not networks:
            raise Error(f"大陆 GeoIP 规则缺少 IPv{version} 地址段。")
        elements = ",\n            ".join(map(str, ipaddress.collapse_addresses(networks)))
        sets.append(f"""
    set cn{version} {{
        type ipv{version}_addr
        flags interval
        elements = {{
            {elements}
        }}
    }}""")
    return f"""add table inet {SS_FIREWALL_TABLE}
delete table inet {SS_FIREWALL_TABLE}
table inet {SS_FIREWALL_TABLE} {{
    {"".join(sets)}
    chain input {{
        type filter hook input priority filter; policy accept;
        meta l4proto {{ tcp, udp }} th dport {port} ip saddr @cn4 counter drop
        meta l4proto {{ tcp, udp }} th dport {port} ip6 saddr @cn6 counter drop
    }}
    chain output {{
        type filter hook output priority -175; policy accept;
        meta skuid {uid} meta mark {SS_EGRESS_MARK:#x} ct direction original ip daddr @cn4 counter reject
        meta skuid {uid} meta mark {SS_EGRESS_MARK:#x} ct direction original ip6 daddr @cn6 counter reject
    }}
}}
"""


def geoip_prefixes(source):
    with tempfile.TemporaryDirectory(prefix="ss-geoip-", dir=DATA) as staging:
        decoded = Path(staging) / "geoip-cn.json"
        run(CORE, "rule-set", "decompile", source, "-o", decoded)
        rules = json.loads(decoded.read_text()).get("rules", [])
        if not rules or any(set(rule) != {"ip_cidr"} or not rule["ip_cidr"] for rule in rules):
            raise Error("大陆 GeoIP 规则必须包含有效的 IP 地址段。")
        prefixes = [ipaddress.ip_network(cidr) for rule in rules for cidr in rule["ip_cidr"]]
        if {prefix.version for prefix in prefixes} != {4, 6} or any(
                prefix.prefixlen == 0 for prefix in prefixes):
            raise Error("大陆 GeoIP 规则须包含 IPv4 和 IPv6，且不能匹配整个地址空间。")
        return prefixes


def apply_ss_firewall(port, check_only=False, geoip_path=None):
    nft = shutil.which("nft")
    if port is None:
        if nft and run(nft, "-t", "list", "table", "inet", SS_FIREWALL_TABLE,
                       capture=True, check=False).returncode == 0:
            run(nft, "delete", "table", "inet", SS_FIREWALL_TABLE)
        return
    if nft is None:
        raise Error("Shadowsocks 大陆限制需要 nft 命令。")
    prefixes = geoip_prefixes(geoip_path or cn_rule_path("geoip"))
    uid = pwd.getpwnam(NAME).pw_uid
    command = [nft, "-c"] if check_only else [nft]
    run(*command, "-f", "-", input=render_ss_firewall(port, uid, prefixes), timeout=45)


def core_service_unit(state):
    port = ss_guard_port(state)
    caps = "CAP_NET_BIND_SERVICE" if port is None else "CAP_NET_BIND_SERVICE CAP_NET_RAW"
    firewall_arg = "clear" if port is None else str(port)
    return f"""[Unit]
Description=sing-box VLESS REALITY and Shadowsocks
Wants=network-online.target nginx.service
After=network-online.target nginx.service nftables.service

[Service]
User={NAME}
Group={NAME}
ExecStartPre=+/usr/bin/python3 {APP}/manage.py queues
ExecStartPre=+/usr/bin/python3 {APP}/manage.py ss-firewall {firewall_arg}
ExecStart={CORE} run -c {CONFIG}
ExecStopPost=+/usr/bin/python3 {APP}/manage.py ss-firewall clear
Restart=on-failure
RestartSec=2
AmbientCapabilities={caps}
CapabilityBoundingSet={caps}
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict

[Install]
WantedBy=multi-user.target
"""


def install_units(state):
    units = {
        SERVICE: core_service_unit(state),
        RENEW_SERVICE: f"""[Unit]
Description=Renew the sing-box fallback HTTPS certificate
Wants=network-online.target
After=network-online.target nginx.service

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 {APP}/manage.py renew
""",
        TIMER: f"""[Unit]
Description=Check the HTTPS certificate for renewal

[Timer]
OnCalendar=*-*-* 00,06,12,18:00:00
RandomizedDelaySec=45min
Persistent=true
Unit={RENEW_SERVICE}

[Install]
WantedBy=timers.target
""",
        GEOIP_SERVICE: f"""[Unit]
Description=Update mainland China GeoIP rules for sing-box
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 {APP}/manage.py update-geoip
""",
        GEOIP_TIMER: f"""[Unit]
Description=Check mainland China GeoIP rules daily

[Timer]
OnCalendar=*-*-* 04:00:00
Persistent=true
Unit={GEOIP_SERVICE}

[Install]
WantedBy=timers.target
""",
    }
    for unit, content in units.items():
        write_file(SYSTEMD / unit, content, 0o644)
    systemctl("daemon-reload")


def sysctl_value(name):
    return run("sysctl", "-n", name, capture=True).stdout.strip()


def configure_bbr():
    congestion = "net.ipv4.tcp_congestion_control"
    queue = "net.core.default_qdisc"
    try:
        load_modules = []
        for module in ("tcp_bbr", "sch_fq"):
            if run("modprobe", module, check=False, capture=True).returncode == 0:
                load_modules.append(module)
        if "bbr" not in sysctl_value("net.ipv4.tcp_available_congestion_control").split():
            raise Error("当前内核未提供原版 BBR。")
        before = {congestion: sysctl_value(congestion), queue: sysctl_value(queue)}
        try:
            run("sysctl", "-w", f"{queue}=fq", f"{congestion}=bbr", capture=True)
            if (sysctl_value(congestion), sysctl_value(queue)) != ("bbr", "fq"):
                raise Error("系统未接受 BBR 和 FQ 设置。")
            if load_modules:
                write_file(BBR_MODULES, "\n".join(load_modules) + "\n", 0o644)
            write_file(BBR_CONF, f"{queue} = fq\n{congestion} = bbr\n", 0o644)
        except (Error, OSError, subprocess.SubprocessError):
            run("sysctl", "-w", *(f"{name}={value}" for name, value in before.items()),
                capture=True, check=False)
            raise
    except (Error, OSError, subprocess.SubprocessError) as exc:
        print(f"BBR + FQ 未生效，继续部署代理。{exc}", file=sys.stderr)
        return
    print("已启用原版 BBR，并将默认队列设为 FQ。")


def apply_interface_queues():
    if not BBR_CONF.is_file():
        return
    if sysctl_value("net.ipv4.tcp_congestion_control") != "bbr":
        return
    routes = json.loads(run("ip", "-j", "-4", "route", "show", "default", capture=True).stdout)
    devices = {route["dev"] for route in routes if "dev" in route}
    replaceable = {"pfifo_fast", "fq_codel", "pfifo", "bfifo"}
    for dev in sorted(devices):
        queues = json.loads(run("tc", "-j", "qdisc", "show", "dev", dev, capture=True).stdout)
        root = next((queue for queue in queues if queue.get("root")), None)
        if root is None:
            print(f"{dev} 无法识别当前 qdisc，保留现有队列。")
            continue
        if root["kind"] == "mq":
            targets = [
                ("parent", queue["parent"]) for queue in queues
                if queue["kind"] in replaceable and "parent" in queue
            ]
        elif root["kind"] in replaceable:
            targets = [("root",)]
        else:
            targets = []
            if root["kind"] != "fq":
                print(f"{dev} 当前使用 {root['kind']}，保留现有队列。")
        for target in targets:
            result = run("tc", "qdisc", "replace", "dev", dev, *target, "fq",
                         capture=True, check=False)
            if result.returncode:
                print(f"{dev} {' '.join(target)} 无法应用 FQ。{result.stderr.strip()}")


def curl_local(domain, port, path="/", *options):
    return run(
        "curl", "-q", "--silent", "--show-error", "--fail", "--max-time", "8",
        "--resolve", f"{domain}:{port}:127.0.0.1", *options, f"https://{domain}:{port}{path}",
        capture=True
    ).stdout


def check_site(state):
    domain, port = state["domain"], state["port"]
    output = curl_local(domain, port, "/", "--noproxy", "*", "--tlsv1.3", "--http2")
    if MARKER not in output:
        raise Error("通过 VLESS 入口打开的 HTTPS 页面不是部署的视频站。")
    result = curl_local(
        domain, port, "/media/coast.mp4", "--noproxy", "*", "--tlsv1.3", "--http2",
        "--range", "0-1023", "--output", os.devnull, "--write-out", "%{http_code} %{http_version}"
    )
    if result != "206 2":
        raise Error(f"视频 HTTP/2 Range 自检失败，实际响应为 {result!r}。")
    handshake = run("openssl", "s_client", "-connect", f"127.0.0.1:{port}", "-servername", domain,
                    "-verify_hostname", domain, "-verify_return_error", "-tls1_3",
                    "-groups", "X25519", "-alpn", "h2", input="", capture=True, check=False)
    if handshake.returncode or "ALPN protocol: h2" not in handshake.stdout:
        raise Error("TLS 1.3、HTTP/2、X25519 或证书域名自检失败。")


def ephemeral_port(transport=socket.SOCK_STREAM):
    with socket.socket(socket.AF_INET, transport) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def client_config(state, protocol, socks_port, udp_port=None, echo_port=None):
    client = {"type": protocol, "server": "127.0.0.1"}
    if protocol == "vless":
        client.update(server_port=state["port"], uuid=state["uuid"], flow=FLOW, tls={
            "enabled": True, "server_name": state["domain"],
            "utls": {"enabled": True, "fingerprint": "chrome"},
            "reality": {"enabled": True, "public_key": state["public_key"], "short_id": state["short_id"]},
        })
    else:
        client.update(server_port=state["ss_port"], method=SS_METHOD, password=state["ss_password"])
    inbounds = [{"type": "mixed", "listen": "127.0.0.1", "listen_port": socks_port}]
    if udp_port is not None:
        inbounds.append({"type": "direct", "listen": "127.0.0.1", "listen_port": udp_port,
                         "network": "udp", "override_address": "127.0.0.1", "override_port": echo_port})
    return {"log": {"level": "warn"}, "inbounds": inbounds, "outbounds": [client]}


@contextmanager
def probe_client(config, port):
    with tempfile.TemporaryDirectory(prefix="probe-", dir=DATA) as staging:
        path = Path(staging) / "client.json"
        write_json(path, config)
        with tempfile.TemporaryFile() as log:
            with subprocess.Popen([CORE, "run", "-c", path], stdout=log, stderr=log) as client:
                try:
                    for _ in range(50):
                        if client.poll() is not None:
                            break
                        try:
                            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                                break
                        except OSError:
                            time.sleep(0.1)
                    else:
                        raise Error("代理自检客户端启动超时。")
                    if client.poll() is not None:
                        log.seek(0)
                        raise Error("代理自检客户端启动失败。 " + log.read().decode(errors="replace").strip())
                    yield
                finally:
                    if client.poll() is None:
                        client.terminate()
                        try:
                            client.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            client.kill()


def check_proxy(state, protocol):
    socks_port = ephemeral_port()
    use_udp = protocol == "shadowsocks"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as echo:
        echo.bind(("127.0.0.1", 0))
        echo.settimeout(0.1)
        echo_port = echo.getsockname()[1]
        udp_port = ephemeral_port(socket.SOCK_DGRAM) if use_udp else None
        config = client_config(state, protocol, socks_port, udp_port, echo_port)
        with probe_client(config, socks_port):
            output = curl_local(state["domain"], FALLBACK_PORT, "/", "--noproxy", "",
                                "--socks5", f"127.0.0.1:{socks_port}")
            if MARKER not in output:
                raise Error(f"{protocol} TCP 代理自检失败。")
            if use_udp:
                check_udp(udp_port, echo)


def check_udp(udp_port, echo):
    stop = threading.Event()

    def echo_packets():
        while not stop.is_set():
            try:
                payload, sender = echo.recvfrom(1024)
                echo.sendto(payload, sender)
            except TimeoutError:
                continue

    responder = threading.Thread(target=echo_packets)
    responder.start()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            payload = secrets.token_bytes(16)
            probe.settimeout(2)
            for _ in range(2):
                probe.sendto(payload, ("127.0.0.1", udp_port))
                try:
                    if probe.recv(1024) == payload:
                        return
                except TimeoutError:
                    pass
        raise Error("Shadowsocks UDP 代理自检失败。")
    finally:
        stop.set()
        responder.join()


def health(state):
    if ss_guard_port(state) is not None:
        require_ss_firewall(state)
        for chain in ("input", "output"):
            run("nft", "list", "chain", "inet", SS_FIREWALL_TABLE, chain, capture=True)
    check_site(state)
    check_proxy(state, "vless")
    if state["ss_enabled"]:
        check_proxy(state, "shadowsocks")


def activate(state, previous, change_web, cn_updates):
    gid = grp.getgrnam(NAME).gr_gid
    for path, data in cn_updates.items():
        write_file(path, data, 0o644)
    with tempfile.TemporaryDirectory(prefix="config-", dir=DATA) as staging:
        candidate = Path(staging) / "config.json"
        write_json(candidate, core_config(state))
        run(CORE, "check", "-c", candidate)
        port = ss_guard_port(state)
        if port is not None:
            apply_ss_firewall(port, check_only=True)
        if change_web:
            if not certificate_ready(state["domain"]):
                http_state = previous or state
                keep_tls = bool(previous and WEB_CONF.is_file() and certificate_ready(previous["domain"]))
                write_file(WEB_CONF, render_web(http_state, keep_tls, pending=state["domain"]), 0o644)
                reload_web()
                issue_certificate(state)
            write_file(WEB_CONF, render_web(state, True), 0o644)
            reload_web()
        write_file(CONFIG, candidate.read_bytes(), 0o640, gid)
        systemctl("restart", SERVICE, timeout=55)
        health(state)
        write_json(STATE, state)


def install_packages():
    packages = ("ca-certificates", "curl", "dnsutils", "git", "iproute2", "kmod", "nftables", "nginx",
                "openssh-client", "openssl", "procps")
    missing = []
    for name in packages:
        pkg = run("dpkg-query", "-W", "--showformat=${db:Status-Status}", name,
                  check=False, capture=True)
        if pkg.stdout != "installed":
            missing.append(name)
    if missing:
        run("apt-get", "update", timeout=240)
        run("apt-get", "install", "-y", "--no-install-recommends", *missing, timeout=360,
            env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"})


def setup_dirs():
    try:
        pwd.getpwnam(NAME)
    except KeyError:
        run("useradd", "--system", "--user-group", "--no-create-home", "--shell", "/usr/sbin/nologin", NAME)
    APP.mkdir(mode=0o755, parents=True, exist_ok=True)
    CONFIG.parent.mkdir(mode=0o750, exist_ok=True)
    os.chown(CONFIG.parent, 0, grp.getgrnam(NAME).gr_gid)
    for name in ("acme", "site"):
        (WEB / name).mkdir(mode=0o755, parents=True, exist_ok=True)


def managed_files():
    return [
        CONFIG, WEB_CONF, CORE, ACME, APP / "manage.py", SHORT_ENTRY, ENTRY, SOURCE_REVISION,
        WEB / "site",
        SYSTEMD / SERVICE, SYSTEMD / RENEW_SERVICE, SYSTEMD / TIMER,
        SYSTEMD / GEOIP_SERVICE, SYSTEMD / GEOIP_TIMER, STATE, GEOIP_DIGEST,
        *(cn_rule_path(kind) for kind in CN_RULE_HASHES),
    ]


def install_node(args):
    source = Path(__file__).resolve().parent
    with lock():
        previous = get_state() if STATE.exists() else None
        if args.update and not previous:
            raise Error("当前尚未安装，请提供 --domain、--ipv4 和 --email。")
        if previous:
            state = previous.copy()
            supplied = {
                "domain": normalize_domain(args.domain) if args.domain else None,
                "ipv4": args.ipv4, "email": args.email, "port": args.vless_port,
            }
            if any(value is not None and state[key] != value for key, value in supplied.items()):
                raise Error("已安装配置与参数不同。请从管理菜单修改 VLESS 域名或端口。")
        else:
            if not all((args.domain, args.ipv4, args.email)):
                raise Error("首次部署需要 --domain、--ipv4 和 --email。")
            state = {
                "domain": normalize_domain(args.domain), "ipv4": validate_ip(args.ipv4),
                "email": validate_email(args.email),
                "port": validate_port(443 if args.vless_port is None else args.vless_port),
                "ss_enabled": False, "ss_port": 8388, "ss_password": "",
                "block_cn_egress": True,
                "ss_non_cn_only": True,
            }
            if any(path.exists() or path.is_symlink() for path in (CONFIG, WEB_CONF, ENTRY, CORE, SYSTEMD / SERVICE)):
                raise Error("检测到同名部署文件但缺少节点状态，请先检查现有安装。")
        if args.country is not None:
            state["country_code"] = normalize_country_code(args.country)
        if SHORT_ENTRY.is_symlink() or (SHORT_ENTRY.exists() and (
                not SHORT_ENTRY.is_file() or SHORT_ENTRY.read_bytes() != LAUNCHER.encode())):
            raise Error(f"{SHORT_ENTRY} 已被其他程序占用。")
        if shutil.which("ss"):
            check_ports(state, previous)
        install_packages()
        require_ss_firewall(state)
        validate_dns(state["domain"], state["ipv4"])
        check_ports(state, previous)
        setup_dirs()
        cn_updates = fetch_cn_rules(state)
        revision = source_revision() if source == SOURCE / "sing-box-reality" else None
        with deployment(managed_files(), ("nginx.service", SERVICE, TIMER, GEOIP_TIMER)):
            with tempfile.TemporaryDirectory(prefix="download-", dir=DATA) as staging:
                install_runtime(source, Path(staging))
            install_units(state)
            if not previous:
                state.update(create_vless_identity())
            if not args.skip_bbr:
                configure_bbr()
            activate(state, previous, change_web=True, cn_updates=cn_updates)
            systemctl("enable", "nginx.service", SERVICE)
            systemctl("enable", "--now", TIMER, GEOIP_TIMER)
            if revision:
                write_file(SOURCE_REVISION, revision + "\n")
            else:
                SOURCE_REVISION.unlink(missing_ok=True)
        print("部署成功。运行 sudo sbm 可管理节点。")
        show_links(state)


def source_revision():
    return run("git", "-C", SOURCE, "rev-parse", "HEAD", capture=True).stdout.strip()


def update_geoip():
    with lock():
        state = get_state()
        if not uses_cn_rules(state):
            print("当前未使用大陆规则，跳过 GeoIP 更新。")
            return
        target = cn_rule_path("geoip")
        with tempfile.TemporaryDirectory(prefix="geoip-update-", dir=DATA) as staging:
            candidate = Path(staging) / target.name
            digest = download(GEOIP_UPDATE_URL, None, candidate)
            data = candidate.read_bytes()
            if target.is_file() and target.read_bytes() == data:
                print("geoip-cn 内容未变。")
                return
            config = json.loads(CONFIG.read_text())
            rule = next((rule for rule in config.get("route", {}).get("rule_set", [])
                         if rule.get("tag") == "geoip-cn" and rule.get("path") == str(target)), None)
            if rule is None:
                raise Error("运行配置中找不到本项目的 geoip-cn 规则。")
            rule["path"] = str(candidate)
            staged_config = Path(staging) / "config.json"
            write_json(staged_config, config)
            run(CORE, "check", "-c", staged_config)
            port = ss_guard_port(state)
            if port is None:
                geoip_prefixes(candidate)
            else:
                apply_ss_firewall(port, check_only=True, geoip_path=candidate)
            active = is_active(SERVICE)
            with deployment([target, GEOIP_DIGEST], (SERVICE,) if active else ()):
                write_file(target, data, 0o644)
                write_file(GEOIP_DIGEST, digest + "\n")
                if active:
                    systemctl("restart", SERVICE, timeout=55)
                    health(state)
        print(f"geoip-cn 已更新（SHA-256 {digest[:12]}）。")


def update_script():
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0",
           "GIT_SSH_COMMAND": "ssh -o BatchMode=yes -o StrictHostKeyChecking=yes"}
    with lock("update.lock"):
        get_state()
        if not shutil.which("git") or not shutil.which("ssh"):
            raise Error("请先安装 git 和 openssh-client。")
        if SOURCE.is_symlink():
            raise Error(f"更新目录不能是符号链接。{SOURCE}")
        try:
            if SOURCE.exists():
                git = ("git", "-C", SOURCE)
                if (not (SOURCE / ".git").is_dir()
                        or run(*git, "remote", "get-url", "origin", capture=True).stdout.strip() != SOURCE_URL
                        or run(*git, "branch", "--show-current", capture=True).stdout.strip() != "main"):
                    raise Error(f"更新目录须检出 MyProxy 仓库的 main 分支。{SOURCE}")
                if run(*git, "status", "--porcelain", capture=True).stdout.strip():
                    raise Error(f"更新目录有本地修改，请先处理。{SOURCE}")
                run(*git, "pull", "--ff-only", "--no-rebase", "origin", "main", env=env, timeout=300)
                revision = source_revision()
                fetched = run(*git, "rev-parse", "FETCH_HEAD", capture=True).stdout.strip()
                if revision != fetched:
                    raise Error(f"更新目录包含未发布的提交。{SOURCE}")
            else:
                with tempfile.TemporaryDirectory(prefix="src-", dir=DATA) as staging:
                    checkout = Path(staging) / "myproxy"
                    run("git", "clone", "--depth", "1", "--branch", "main", SOURCE_URL, checkout,
                        env=env, timeout=300)
                    checkout.rename(SOURCE)
                revision = source_revision()
        except subprocess.CalledProcessError as exc:
            raise Error("无法同步 MyProxy。请检查 GitHub 连接、主机密钥和 root 的仓库读取权限。") from exc
        if SOURCE_REVISION.is_file() and SOURCE_REVISION.read_text().strip() == revision:
            print(f"已是最新版本（{revision[:8]}）。")
            return False
        run("bash", SOURCE / "sing-box-reality" / "install.sh", "--update", timeout=1200)
        return True


def change_state(previous, changed):
    with lock():
        if get_state() != previous:
            raise Error("配置已被其他会话修改，请重新选择菜单操作。")
        if not is_active(SERVICE):
            raise Error("请先从服务菜单启动 sing-box。")
        check_ports(changed, previous)
        require_ss_firewall(changed)
        domain_changed = previous["domain"] != changed["domain"]
        if domain_changed:
            validate_dns(changed["domain"], changed["ipv4"])
        change_web = domain_changed or previous["port"] != changed["port"]
        cn_updates = fetch_cn_rules(changed)
        files, units = [STATE, CONFIG, *cn_updates], [SERVICE]
        change_service = ss_guard_port(changed) != ss_guard_port(previous)
        if change_service:
            files.append(SYSTEMD / SERVICE)
        if change_web:
            files.append(WEB_CONF)
            units.insert(0, "nginx.service")
        with deployment(files, units):
            if change_service:
                write_file(SYSTEMD / SERVICE, core_service_unit(changed), 0o644)
                systemctl("daemon-reload")
            activate(changed, previous, change_web, cn_updates)


def show_links(state):
    print(node_link(state, "vless"))
    if state["ss_enabled"]:
        print(node_link(state, "shadowsocks"))


def set_node_country(value):
    code = normalize_country_code(value)
    with lock():
        state = get_state()
        if state.get("country_code") != code:
            state["country_code"] = code
            write_json(STATE, state)
    show_links(state)


def status(state):
    domain, port = state["domain"], state["port"]
    authority = domain if port == 443 else f"{domain}:{port}"
    print(f"视频站 https://{authority}/")
    print(f"VLESS / REALITY SNI {domain}，TCP {port}")
    print(f"Shadowsocks TCP/UDP {state['ss_port']}" if state["ss_enabled"] else "Shadowsocks 已停用")
    print("SS 禁止大陆访问", "已启用" if state.get("ss_non_cn_only", True) else "已关闭")
    print("禁止访问大陆", "已启用" if state.get("block_cn_egress", True) else "已关闭")
    sockets = [("TCP", 80), ("TCP", port), ("TCP", FALLBACK_PORT)]
    if state["ss_enabled"]:
        sockets += [("TCP", state["ss_port"]), ("UDP", state["ss_port"])]
    for transport, selected_port in sockets:
        print(f"{transport} {selected_port}", *listener(transport, selected_port), sep="\n")
    cert, _ = cert_paths(domain)
    run("openssl", "x509", "-in", cert, "-noout", "-enddate", check=False)
    systemctl("status", "--no-pager", "--lines=8", SERVICE, "nginx.service", TIMER, check=False)
    print("TCP 拥塞算法", sysctl_value("net.ipv4.tcp_congestion_control"))
    print("默认 qdisc", sysctl_value("net.core.default_qdisc"))
    run("tc", "qdisc", "show", check=False)


def vless_menu(state):
    print("1. 修改自有域名和 SNI\n2. 修改 VLESS 端口\n3. 轮换 UUID、REALITY 密钥和 Short ID")
    selected = input("选择 [回车返回] ").strip()
    if not selected:
        return
    changed = state.copy()
    if selected == "1":
        changed["domain"] = normalize_domain(input("新域名（先将 A 记录指向 VPS） "))
    elif selected == "2":
        changed["port"] = validate_port(input("新 TCP 端口（标准 HTTPS 使用 443） "))
    elif selected == "3":
        if input("旧 VLESS 链接将失效，输入 ROTATE 继续 ").strip() != "ROTATE":
            return
        changed.update(create_vless_identity())
    else:
        raise Error("请选择菜单中的编号。")
    if changed == state:
        return
    change_state(state, changed)
    print(node_link(changed, "vless"))
    if changed["domain"] != state["domain"] and changed["ss_enabled"]:
        print(node_link(changed, "shadowsocks"))
    if changed["port"] != state["port"]:
        print(f"请在云安全组和主机防火墙放行 TCP {changed['port']}。")


def ss_menu(state):
    enabled = state.get("ss_non_cn_only", True)
    print(f"1. 启用或停用\n2. 修改端口\n3. 轮换密码\n4. 禁止大陆访问（{'开' if enabled else '关'}）")
    selected = input("选择 [回车返回] ").strip()
    if not selected:
        return
    changed = state.copy()
    if selected == "4":
        action = "关闭" if enabled else "启用"
        print("此设置同时限制 Shadowsocks 的大陆来源和目标。")
        if input(f"{action}并重启 sing-box？输入 y 继续 [回车返回] ").strip().lower() != "y":
            return
        change_state(state, {**state, "ss_non_cn_only": not enabled})
        print(f"SS 禁止大陆访问已{action}。")
        return
    if selected == "1":
        if state["ss_enabled"]:
            if input("停用 Shadowsocks？输入 y 继续 ").strip().lower() != "y":
                return
            changed["ss_enabled"] = False
        else:
            port = input(f"TCP/UDP 端口 [默认 {state['ss_port']}] ").strip() or state["ss_port"]
            changed.update(ss_enabled=True, ss_port=validate_port(port, shadow=True))
            if not state["ss_password"]:
                changed["ss_password"] = secrets.token_hex(32)
    elif selected == "2" and state["ss_enabled"]:
        changed["ss_port"] = validate_port(input("新 TCP/UDP 端口 "), shadow=True)
    elif selected == "3" and state["ss_enabled"]:
        if input("旧 Shadowsocks 链接将失效，输入 ROTATE 继续 ").strip() != "ROTATE":
            return
        changed["ss_password"] = secrets.token_hex(32)
    else:
        raise Error("请先启用 Shadowsocks，或选择可用的菜单项。")
    if changed == state:
        return
    change_state(state, changed)
    if changed["ss_enabled"]:
        print(node_link(changed, "shadowsocks"))
        if not state["ss_enabled"] or changed["ss_port"] != state["ss_port"]:
            print(f"请在云安全组和主机防火墙放行 TCP 和 UDP {changed['ss_port']}。")
    else:
        print("Shadowsocks 已停用。")


def cn_egress_menu(state):
    enabled = state.get("block_cn_egress", True)
    action = "关闭" if enabled else "启用"
    print(f"禁止访问大陆当前{'已启用' if enabled else '已关闭'}。")
    if input(f"{action}后将重启 sing-box。输入 y {action} [回车返回] ").strip().lower() != "y":
        return
    change_state(state, {**state, "block_cn_egress": not enabled})
    print(f"禁止访问大陆已{action}。")


def restart_core():
    with lock():
        systemctl("restart", SERVICE, timeout=55)
        if not is_active(SERVICE):
            raise Error("sing-box 重启后未进入运行状态。运行 sudo sbm status 查看状态和日志。")
    print("sing-box 已重启。")


def service_menu():
    print("1. 启动 sing-box\n2. 停止 sing-box（暂停视频站公网 HTTPS）\n3. 重启 sing-box")
    choice = input("选择 [回车返回] ").strip()
    actions = {"1": "start", "2": "stop", "3": "restart"}
    if not choice:
        return
    if choice not in actions:
        raise Error("请选择菜单中的编号。")
    action = actions[choice]
    if action == "restart":
        restart_core()
    else:
        with lock():
            systemctl(action, SERVICE, timeout=55)


def uninstall():
    if input("将删除节点配置及凭据，输入 UNINSTALL 继续 ").strip() != "UNINSTALL":
        return False
    with lock():
        get_state()
        files = managed_files()
        with deployment(files, ("nginx.service", SERVICE, TIMER, GEOIP_TIMER)):
            systemctl("disable", "--now", TIMER, GEOIP_TIMER, SERVICE)
            systemctl("stop", "--no-block", RENEW_SERVICE, GEOIP_SERVICE)
            apply_ss_firewall(None)
            WEB_CONF.unlink(missing_ok=True)
            reload_web()
            for path in files:
                remove_managed_path(path)
            systemctl("daemon-reload")
    print("已卸载节点。系统软件包、证书和 VPS 的 BBR 设置已保留。")
    return True


def menu():
    while True:
        state = get_state()
        ss_restriction = "开" if state.get("ss_non_cn_only", True) else "关"
        cn_egress = "开" if state.get("block_cn_egress", True) else "关"
        print(f"""
sing-box 管理
1. 状态、监听和最近日志
2. 查看节点链接
3. 管理 VLESS / REALITY
4. 管理 Shadowsocks · SS 禁止大陆访问（{ss_restriction}）
5. 服务启停
6. 检查回落及代理
7. 检查证书续期
8. 更新脚本
9. 卸载
10. 禁止访问大陆（{cn_egress}）
11. 说明
12. 设置节点国旗
13. 重启代理内核
0. 退出
""")
        try:
            choice = input("选择 ").strip()
            if choice in ("0", ""):
                return
            if choice == "1":
                status(state)
            elif choice == "2":
                show_links(state)
            elif choice == "3":
                vless_menu(state)
            elif choice == "4":
                ss_menu(state)
            elif choice == "5":
                service_menu()
            elif choice in ("6", "7"):
                with lock():
                    if choice == "6":
                        health(get_state())
                        print("视频站与已启用的代理均通过自检。")
                    else:
                        renew_certificate(get_state())
            elif choice == "8":
                if update_script():
                    os.execv(SHORT_ENTRY, [str(SHORT_ENTRY)])
            elif choice == "9":
                if uninstall():
                    return
            elif choice == "10":
                cn_egress_menu(state)
            elif choice == "11":
                print("""
使用说明

用「1」查看服务、监听和日志，用「2」获取节点链接，用「6」检查视频站回落和代理连通性。
用「3」修改 VLESS 的域名、SNI、端口或凭据。
用「4」管理 Shadowsocks。其子菜单「禁止大陆访问」默认开启，限制 SS 的大陆来源和目标，需要 nftables。
主菜单「10」的「禁止访问大陆」默认开启，限制 VLESS 和 Shadowsocks 代理连接的目标。
用「7」触发一次证书续期检查。请保持公网 TCP 80 可用于证书验证。
用「8」从 MyProxy 私有仓库更新。VPS 的 root 需要该仓库的 SSH 读取权限。
用「12」设置节点国旗。节点名取 SNI 的第一段，例如 🇺🇸 nature-vless 和 🇺🇸 nature-ss。
用「13」或 sudo sbm restart 重启代理内核。重启期间代理连接会短暂中断。
应用代理设置和更新脚本时会重启 sing-box，现有代理连接可能短暂中断。
""".strip())
                input("按回车返回菜单 ")
            elif choice == "12":
                code = input("两位国家或地区代码 [例如 US，回车返回] ").strip()
                if code:
                    set_node_country(code)
            elif choice == "13":
                restart_core()
            else:
                print("请选择菜单中的编号。")
        except EOFError:
            return
        except (Error, ValueError, OSError, subprocess.SubprocessError) as exc:
            print(f"操作失败。{exc}", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description="管理 VLESS REALITY 和 Shadowsocks")
    commands = parser.add_subparsers(dest="command")
    install = commands.add_parser("install", help="部署或更新")
    install.add_argument("--domain", help="自己的子域名，作为节点、SNI 和证书名称")
    install.add_argument("--ipv4", help="VPS 公网 IPv4")
    install.add_argument("--email", help="Let's Encrypt 注册邮箱")
    install.add_argument("--country", help="节点国旗的两位国家或地区代码，例如 US")
    install.add_argument("--vless-port", type=int, help="首次安装的 VLESS TCP 端口，默认 443")
    install.add_argument("--skip-bbr", action="store_true", help="跳过本次安装的 BBR 配置")
    install.add_argument("--update", action="store_true", help="更新现有安装并保留节点配置")
    commands.add_parser("links", help="显示已启用节点的链接")
    country = commands.add_parser("country", help="设置节点国旗并输出链接")
    country.add_argument("code", help="两位国家或地区代码，例如 US")
    commands.add_parser("status", help="显示服务和证书状态")
    commands.add_parser("restart", help="重启代理内核")
    commands.add_parser("check", help="检查站点和代理")
    commands.add_parser("renew", help="运行证书续期检查")
    commands.add_parser("update", help="从 MyProxy 私有仓库更新")
    commands.add_parser("update-geoip", help="立即检查并更新大陆 GeoIP 规则")
    commands.add_parser("queues", help=argparse.SUPPRESS)
    firewall = commands.add_parser("ss-firewall", help=argparse.SUPPRESS)
    firewall.add_argument("guard")
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise Error("请以 root 或 sudo 运行。")
    if args.command == "install":
        install_node(args)
    elif args.command == "links":
        show_links(get_state())
    elif args.command == "country":
        set_node_country(args.code)
    elif args.command == "status":
        status(get_state())
    elif args.command == "restart":
        restart_core()
    elif args.command == "update":
        update_script()
    elif args.command == "update-geoip":
        update_geoip()
    elif args.command in ("check", "renew"):
        with lock():
            action = health if args.command == "check" else renew_certificate
            action(get_state())
    elif args.command == "queues":
        try:
            apply_interface_queues()
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            print(f"未能配置实际网卡队列。{exc}", file=sys.stderr)
    elif args.command == "ss-firewall":
        apply_ss_firewall(None if args.guard == "clear" else validate_port(args.guard, shadow=True))
    else:
        menu()


def interrupted(*_):
    raise KeyboardInterrupt


if __name__ == "__main__":
    os.umask(0o022)
    signal.signal(signal.SIGHUP, interrupted)
    signal.signal(signal.SIGTERM, interrupted)
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except (Error, ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(f"操作失败。{exc}")
