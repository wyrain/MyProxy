# sing-box 一键部署

适用于运行 systemd 的 Debian 12/13，支持 amd64 和 arm64。首装启用一个 VLESS + REALITY + XTLS Vision 节点。Shadowsocks 由管理菜单启用。

## 准备和安装

1. 为自有子域名添加一条直接指向 VPS 公网 IPv4 的 A 记录。此版本使用纯 DNS 解析和 IPv4，请移除此子域名上的 AAAA 或 CNAME 记录并关闭 CDN 代理。
2. 在云安全组和 VPS 防火墙开放公网 TCP 80、443。TCP 443 由 sing-box 独占。Nginx 在 TCP 80 提供 ACME 验证和 HTTPS 跳转，在回环地址 `127.0.0.1:8443` 提供视频站。现有 Caddy、Nginx 等服务已占用代理端口时，安装会显示监听进程并停止。
3. 把私有仓库中的完整部署目录取到 VPS，执行下面的命令。替换示例域名、IPv4 和邮箱。

```bash
sudo bash ./install.sh --domain video.example.com --ipv4 VPS_PUBLIC_IPV4 --email you@example.com
```

脚本会在视频站和 VLESS 自检通过后打印 `vless://` 链接。用支持 REALITY Vision 的客户端导入，并从 VPS 外部访问 `https://你的子域名/` 完成公网验证。脚本会复用同域名的节点凭据和有效证书，重复执行可用于恢复或更新部署。

## 视频站

「旷野片库」包含八部自然短片、分类目录、独立播放窗和可分享的影片链接。封面来自片中的真实画面。MP4 和 WebP 均随仓库部署，由本机 Nginx 提供，支持视频进度拖动。影片详情链接至各自的原始素材，画面经过剪辑及网页编码。 [美国地质调查局航拍档案](https://www.usgs.gov/media/videos/california-coastal-surveys-b-roll-aerial-footage) · [美国国家公园管理局影像档案](https://www.nps.gov/redw/learn/photosmultimedia/broll.htm)

已安装上一版的 VPS，从更新后的部署目录执行 `sudo bash ./install.sh --update`。安装器会整体更换站点文件并执行回落自检，失败时会恢复上一版站点。

## 日常管理

```bash
sudo sing-box-manage
sudo sing-box-manage links
sudo sing-box-manage check
```

- **VLESS** 支持修改自有域名和 SNI、修改 TCP 端口、轮换 UUID、REALITY 密钥和 Short ID。切换域名前先配置新域名的 DNS。切换成功后使用输出的新链接。
- **VLESS 端口** 默认为 443。改到其他端口后，代理和网站一起迁移，网站地址变为 `https://域名:新端口/`。在变更前放行新端口。端口 80 继续用于 ACME 和跳转。
- **Shadowsocks** 默认关闭。开启时选择 TCP/UDP 端口，默认 8388，使用 `chacha20-ietf-poly1305`。在防火墙放行所选端口的 TCP 和 UDP。菜单提供 `ss://`、端口修改、密码轮换和停用。重新启用会复用已保存的密码。
- **Shadowsocks 仅允许非中国大陆来源和目标** 默认开启，在「管理 Shadowsocks → 4」中设置。它按大陆 IPv4/IPv6 地址段过滤 Shadowsocks 端口的 TCP/UDP 入口，并以独立出站标记过滤该节点访问的目标地址。sing-box 同时拒绝命中大陆域名规则的代理会话。作为落地代理使用时，前置节点的出口地址须为非大陆 IP。
- **Shadowsocks 限制的部署条件** 包括 Debian 的 `nftables` 软件包和支持 `SO_MARK` 的内核。已有 Shadowsocks 节点升级后会采用此默认设置，防火墙校验失败会回滚。规则由 sing-box 服务启动时加载到独立 nftables 表。如果另外的防火墙工具执行过全量规则刷新，运行 `sudo sing-box-manage check` 检查，并通过服务菜单重启以重新加载。 [nftables 文档](https://netfilter.org/projects/nftables/manpage.html) · [Linux SO_MARK](https://man7.org/linux/man-pages/man7/socket.7.html)
- **VLESS 的大陆出站限制** 由主菜单 `10` 管理。
- **阻断代理访问中国大陆** 在管理菜单选择 `10` 启用或关闭，默认关闭。规则检查 VLESS 或 Shadowsocks 代理会话的目标，匹配大陆域名或 IPv4/IPv6 地址时拒绝请求。对其余域名请求，sing-box 使用 VPS 的 DNS 解析后检查目标 IP。首次启用会下载并校验规则集，开关状态在更新后继续生效。同一 UDP 会话内的多目标流量需要系统出站规则逐包约束。 [规则数据](https://github.com/MetaCubeX/meta-rules-dat/tree/12381b9cde2576c8b0bd43bb09af463ec7a75d12/geo)
- **服务和证书** 可查看服务状态和日志，运行连通性检查，或触发一次续期检查。两个协议共用一个 sing-box 实例，应用变更时已有连接可能短暂中断。
- **更新脚本** 在可信的私有仓库检出新版本，选择主菜单 `8` 并输入该 `install.sh` 的绝对路径，也可执行 `sudo bash ./install.sh --update`。配置、证书和启用状态随更新保留。
- **说明** 选择主菜单 `11` 查看节点、检查、证书和更新的用法。
- **卸载** 在菜单确认后移除本项目的节点配置、管理工具、站点和服务单元。系统软件包、证书和 VPS 级 BBR 设置保留。

## 网络与证书

- 安装默认启用内核原版 BBR 和默认 FQ。sing-box 启动时会尝试把默认路由网卡的常见默认队列切换为 FQ，自定义队列和不支持的网卡会在日志中显示。用管理菜单的状态页查看实际拥塞算法和网卡队列。内核不支持时仍可部署代理，首次部署也可以传 `--skip-bbr` 跳过设置。 [Linux 内核文档](https://docs.kernel.org/networking/ip-sysctl.html#tcp-variables)
- acme.sh 通过 Let's Encrypt HTTP-01 签发自有域名的 ECDSA P-256 证书。systemd 定时检查续期，续期后自动重载 Nginx。普通浏览器可在 443 协商 TLS 1.3、HTTP/2 和 X25519。X25519 用于 TLS 密钥协商及 REALITY 密钥，VLESS Vision 使用 TCP。 [acme.sh](https://github.com/acmesh-official/acme.sh) · [TLS 1.3 规范](https://www.rfc-editor.org/info/rfc9846/)
- 节点配置位于 `/var/lib/sing-box-reality/state.json`，由 root 管理。节点分享链接包含访问凭据，请按密码管理。
