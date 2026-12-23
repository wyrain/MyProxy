# MyProxy

基于 sing-box 的自用 VPS 代理节点部署脚本，提供 VLESS + REALITY + XTLS Vision 和 Shadowsocks 两种协议，并附带本地视频伪装站、证书续期、拥塞控制、节点管理和自动更新。

## 功能概览

| 功能 | 说明 |
| --- | --- |
| VLESS 节点 | VLESS + REALITY + XTLS Vision，默认使用 TCP 443 |
| 自有 SNI | 使用自建域名作为节点地址、SNI 和 HTTPS 证书名称 |
| 回落站点 | Nginx 提供公网 80 端口验证和 HTTPS 跳转，视频站运行在本机 `127.0.0.1:8443` |
| Shadowsocks | 可选启用，使用 `chacha20-ietf-poly1305`，支持 TCP 和 UDP |
| SS 大陆限制 | 默认禁止大陆来源直接连接 SS 端口 |
| 证书管理 | 使用 acme.sh 申请和续期自有域名的 ECDSA 证书 |
| 网络优化 | 首次部署尝试启用原版 BBR 和 FQ |
| 自动维护 | 自动检查证书，Shadowsocks 的 `geoip-cn` 规则每天更新 |
| 管理命令 | 提供 `sbm` 菜单、链接查看、健康检查、重启和更新命令 |

## 运行环境

- Debian 12 或 Debian 13
- systemd 已运行
- amd64 或 arm64 VPS
- root 权限
- 一个直接解析到 VPS 公网 IPv4 的自有子域名
- 云安全组和主机防火墙允许 TCP 80、443

脚本会在首次运行时通过 APT 安装缺少的软件包，包括 Nginx、`nftables`、OpenSSL、DNS 工具和网络工具。

## 部署前准备

### 1. 配置域名

为节点准备一个单独的子域名，例如 `nature.example.com`。

将它的 A 记录直接指向 VPS 公网 IPv4，并移除 AAAA、CNAME 等冲突记录。不要开启 CDN 代理。TCP 443 由 sing-box 使用，TCP 80 由 Nginx 用于 ACME 验证和跳转。

### 2. 使用公开仓库一键部署

安装和更新均从 GitHub 通过 HTTPS 获取公开压缩包。VPS 只需用 `curl` 或 `wget` 下载入口脚本，无需安装 Git、`openssh-client` 或配置仓库凭据。安装器在临时目录解压并运行，执行结束后清理下载文件。

## 首次安装

替换示例中的域名、公网 IPv4、邮箱和国家或地区代码，然后粘贴执行。

```bash
curl -fsSLo myproxy-install.sh https://raw.githubusercontent.com/wyrain/MyProxy/main/install.sh && \
sudo bash ./myproxy-install.sh \
  --domain nature.example.com \
  --ipv4 VPS_PUBLIC_IPV4 \
  --email you@example.com \
  --country US
```

如果系统没有 `curl`，可以使用 `wget`。

```bash
wget -qO myproxy-install.sh https://raw.githubusercontent.com/wyrain/MyProxy/main/install.sh && \
sudo bash ./myproxy-install.sh \
  --domain nature.example.com \
  --ipv4 VPS_PUBLIC_IPV4 \
  --email you@example.com \
  --country US
```

安装器会完成以下工作

1. 检查并安装系统依赖
2. 下载并校验固定版本的 sing-box 和 acme.sh
3. 生成 VLESS UUID、REALITY 密钥和 Short ID
4. 申请自有域名证书
5. 配置 Nginx、视频站和 systemd 服务
6. 配置 BBR 和默认 FQ
7. 运行视频站、VLESS 和已启用 Shadowsocks 的自检
8. 输出节点分享链接

安装成功后，保存终端输出的 `vless://` 链接。Shadowsocks 需要进入管理菜单后手动启用。

## 节点名称

分享链接名称使用「国旗 + SNI 第一段 + 协议名」格式。

例如域名为 `nature.example.com`，国家代码为 `US`，节点名称会是

```text
🇺🇸 nature-vless
🇺🇸 nature-ss
```

安装后可以使用菜单 `11`，或执行下面的命令重新设置国旗并输出链接。

```bash
sudo sbm country US
```

## 日常管理

```bash
sudo sbm
sudo sbm links
sudo sbm status
sudo sbm check
sudo sbm restart
sudo sbm update
```

旧的 `sing-box-manage` 命令仍然保留，可以继续使用。

### 一级菜单

| 菜单 | 作用 |
| --- | --- |
| `1` | 查看服务状态、监听端口、证书和最近日志 |
| `2` | 输出 VLESS 和已启用 Shadowsocks 链接 |
| `3` | 修改 VLESS 域名、SNI、端口或轮换凭据 |
| `4` | 启用或停用 Shadowsocks，修改端口、密码和 SS 大陆直连限制 |
| `5` | 启动、停止或重启 sing-box 服务 |
| `6` | 检查视频站回落和代理连通性 |
| `7` | 手动检查证书续期 |
| `8` | 从公开仓库更新脚本 |
| `9` | 卸载本项目的节点和服务 |
| `10` | 查看说明 |
| `11` | 设置节点国旗 |
| `12` | 快速重启代理内核 |

### Shadowsocks 默认限制

Shadowsocks 默认关闭。启用后默认开启「禁止大陆直连」选项。

- TCP 和 UDP 入口会拒绝大陆 IPv4/IPv6 来源
- 规则使用独立 nftables 表过滤 SS 端口入口
- 关闭 SS 大陆限制前，需要确认 VPS 用途和上游网络环境

此限制只作用于 Shadowsocks 的入站连接。VLESS 和 Shadowsocks 的主动访问目标都不使用大陆目标拦截。

### GeoIP 规则更新

Shadowsocks 入口过滤使用的 `geoip-cn` 规则每天按 VPS 本地时间 04:00 检查更新，定时器错过后会在下次启动时补跑。更新内容会先下载、校验并通过 nftables 规则检查，失败时继续保留旧规则。

手动检查规则

```bash
sudo sbm update-geoip
sudo journalctl -u sing-box-reality-geoip.service
```

## 更新已有安装

### 已经使用新版本管理器

直接执行

```bash
sudo sbm update
```

菜单 `8` 也会执行相同更新。管理器会下载 `main` 的压缩包，内容有变化时运行升级安装器。节点 UUID、REALITY 密钥、域名、证书、端口和协议启用状态会保留。

### 旧版本首次升级

如果已装的是仍通过 Git 或 SSH 更新的旧版，执行一次下面的命令切换到 HTTPS 更新。

```bash
curl -fsSLo myproxy-install.sh https://raw.githubusercontent.com/wyrain/MyProxy/main/install.sh && \
sudo bash ./myproxy-install.sh --update
```

升级成功后即可使用 `sudo sbm update`。

## 端口和服务关系

| 端口 | 服务 | 用途 |
| --- | --- | --- |
| TCP 80 | Nginx | ACME HTTP-01 验证和跳转 |
| TCP 443 | sing-box | VLESS REALITY 节点，默认端口 |
| TCP 8443 | Nginx 本地监听 | 视频回落站，只监听 `127.0.0.1` |
| TCP/UDP 8388 | sing-box | Shadowsocks 默认端口，启用后才使用 |

TCP 443 不能同时被 Caddy、旧 Nginx 配置或其他代理服务占用。安装时会检查监听进程。修改 VLESS 或 Shadowsocks 端口后，还需要同步修改云安全组和 VPS 防火墙规则。

## 证书、TLS 和 REALITY

- SNI 使用自有域名，不使用微软、苹果等第三方大厂域名
- 域名使用纯 DNS 解析，不经过 Cloudflare 等 CDN 代理
- 回落站使用自有域名证书
- 证书由 acme.sh 通过 Let's Encrypt HTTP-01 申请和续期
- 浏览器 HTTPS 支持 TLS 1.3、HTTP/2 和 X25519 密钥协商
- VLESS 使用 REALITY 密钥和 XTLS Vision

公网 TCP 80 需要保持可访问，否则证书续期会失败。

## 故障排查

### Nginx 占用了代理端口

运行 `sudo nginx -T` 查看已加载的配置文件，定位监听代理端口的 `listen` 指令，默认端口为 TCP 443。修改相关站点后，用 `sudo nginx -t` 校验并重载 Nginx。MyProxy 需要 Nginx 在 TCP 80 上处理 ACME HTTP-01 验证。

### 首次部署自检失败

安装器启动代理后会短暂重试 HTTPS 连接失败，并在最终报错中显示 curl 的具体错误。回滚会恢复原有配置及服务状态，清理本次新增的受管文件。已安装的软件包、已签发的证书和 ACME 数据，以及已应用的 BBR/FQ 设置会保留。排除报错原因后，可用原命令重试首次安装。

### 查看服务状态

```bash
sudo sbm status
sudo systemctl status sing-box-reality.service --no-pager
sudo journalctl -u sing-box-reality.service -n 100 --no-pager
```

### 代理突然连不上

先重启 sing-box，再运行自检。

```bash
sudo sbm restart
sudo sbm check
```

### Shadowsocks 自检失败

检查 nftables 和 SS 规则表。

```bash
sudo nft list table inet sing_box_reality_ss
sudo sbm check
```

如果 VPS 的其他防火墙工具刷新了完整 nftables 规则，可以通过菜单 `5` 重启 sing-box，让项目规则重新加载。

## 卸载

进入 `sudo sbm`，选择菜单 `9`，输入 `UNINSTALL` 确认。卸载会删除本项目的节点配置、管理工具、视频站和 systemd 服务，系统软件包、证书和 VPS 级 BBR 配置会保留。

## 目录说明

```text
/var/lib/sing-box-reality/state.json       节点状态和凭据
/etc/sing-box-reality/config.json          sing-box 运行配置
/usr/local/lib/sing-box-reality/           sing-box、acme.sh 和管理脚本
/usr/local/bin/sbm                         管理命令入口
/var/www/sing-box-reality/site/            本地视频站文件
```

节点状态和分享链接包含敏感凭据。请限制文件权限，不要把 `state.json`、私钥或完整分享链接提交到公开位置。

## 目录结构

```text
MyProxy/
├── README.md
├── install.sh
└── sing-box-reality/
    ├── install.sh
    ├── manage.py
    └── site/
```

进入 [sing-box-reality/README.md](sing-box-reality/README.md) 可以查看更细的部署说明和实现约束。
