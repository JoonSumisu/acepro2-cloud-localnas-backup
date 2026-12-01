# 07 · 部署

[← 总览](../../README.zh-CN.md) · [English](../en/07-deployment.md) · 上一篇：[坑](06-pitfalls.md)

三块东西，全在你自己的局域网里：路由器上的 **DNS 重定向**、路由器转发到的 **TLS 端点**、以及
**假云**服务本身。下面是现在实际在跑的东西（地址已换成示例），然后是替代方案和日常命令。

## 1. 架构

~~~
 camera (Wi-Fi station) ── DHCP ──▶ router 192.168.1.1 (OpenWrt, dnsmasq + fw4)
                                      │ address=/service-cloud-test.insta360.com/192.168.1.251
                                      │ address=/cam.example.duckdns.org/192.168.1.251
                                      │ alias 192.168.1.251 on br-lan, DNAT :443 → NAS :8443 (+SNAT)
                                      ▼
                                   NAS 192.168.1.10:8443  ◀── ap2cloud.service (fake_cloud.py, 只用 Python 3 标准库)
                                                            certs/fullchain2.pem (Let's Encrypt, acme.sh DNS-01)
~~~

为什么要别名 + 转发这么绕：相机永远连 **443 端口**，而且连两次 —— 一次是 API 域名，一次是
PUT URL（`oss_url_base`），后者必须是一个能解析的 `https://` URL。我们的 NAS 上 80/443 已被
nginx 占用，所以服务监听 8443，由路由器的 nft 规则把 `192.168.1.251:443` 变成这个服务。如果你
的主机 443 空闲，把两条 DNS 直接指向它，nft 那部分可以跳过。

## 2. 路由器（OpenWrt / 基于 OpenWrt 的系统）

`deploy/router/openwrt/router_setup.sh` 通过 ssh 一次做完：

~~~
ROUTER_SSH=root@192.168.1.1 LAN_IFACE=br-lan ALIAS_IP=192.168.1.251 \
BACKEND_IP=192.168.1.10 BACKEND_PORT=8443 CERT_DOMAIN=cam.example.duckdns.org \
sh deploy/router/openwrt/router_setup.sh
~~~

它配置的内容（全部持久）：

| 组件 | 位置 | 检查 |
|---|---|---|
| DNS 应答 | `uci dhcp`：`address=/service-cloud-test.insta360.com/<alias>` 和 `address=/<证书域名>/<alias>` | `nslookup service-cloud-test.insta360.com 192.168.1.1` |
| 别名地址 | `uci network.ap2alias`（br-lan 上的静态地址），加入 `lan` 防火墙 zone | `ip addr show br-lan` |
| DNAT / SNAT | `/etc/nftables.d/20-ap2cloud.nft`：`dstnat` 规则 `iifname br-lan ip daddr <alias> tcp dport 443 dnat to <后端>:<端口>`，`srcnat` 规则 `oifname br-lan ip daddr <后端> tcp dport <端口> snat to <alias>` | `nft list chain inet fw4 dstnat` |

`router_teardown.sh` 全部删除。`hijack_probe.sh` 是 03 里的*观测*版本：只有 DNS 那一行加一个
tcpdump，不转发 —— 在还没有服务器之前用来看 ClientHello。

其它路由器：任何能覆盖单条 DNS 记录的东西（Pi-hole、AdGuard Home、dnsmasq），再加上要么转发
443、要么让服务主机自己占 443，都可以。

## 3. 证书

Let's Encrypt DNS-01，**在服务器主机上**签发，续期时才能重启服务：

~~~
curl https://get.acme.sh | sh -s email=you@example.com
export DuckDNS_Token=…            # 或你的 DNS 提供商的 API 变量
~/.acme.sh/acme.sh --issue --dns dns_duckdns -d cam.example.duckdns.org --keylength ec-256
~/.acme.sh/acme.sh --install-cert -d cam.example.duckdns.org --ecc \
  --fullchain-file /opt/acepro2-cloud/server/certs/fullchain.pem \
  --key-file       /opt/acepro2-cloud/server/certs/key.pem \
  --reloadcmd      /opt/acepro2-cloud/server/deploy_cert.sh
~~~

`deploy/acme/deploy_cert.sh`（reloadcmd）规范化链、拒绝部署少于 2 张证书或有效期不足 30 天的链、
检查 key 匹配、原子写入 `certs/fullchain2.pem`、通过免密 sudo 规则重启服务、最后比对实际下发的
叶子证书。acme.sh 自己会装每日 cron。

相机的 bundle 是 2023 年的；当前任何 Let's Encrypt 链（ISRG Root X1/X2，或 USERTrust 交叉签名）
都在里面。

## 4. 服务

`fake_cloud/fake_cloud.py` 是单文件 Python 3 HTTP 服务器，TLS 用标准库 —— 不需要 pip 包。
`/opt/acepro2-cloud` 下的布局：

~~~
server/   fake_cloud.py  test_fc.py  migrate_layout.py  config.json  deploy_cert.sh  certs/
files/    Photo/  Video/  Live/        ← IMG_*.jpg · VID_*.mp4 · LIV_* jpg + mp4 成对
meta/     <file>.meta.json             ← mediaId、itemId、每片 MD5、拍摄时间
parts/    传输中的原始 8 MiB 分片（组装后删除）
logs/     cloud.log  requests/*.json   ← 请求日志和原始 API body
state/    state.json                   ← localMediaId → mediaId/itemId/分片进度/路径
~~~

`config.json`（见 `fake_cloud/config.example.json`）：

| 键 | 含义 |
|---|---|
| `https_port` / `http_port` | 给相机的 TLS 监听；明文 HTTP 管理端口（status/set/reack） |
| `oss_url_base` | **必填**；相机 PUT 分片用的公共 `https://` 基址（`https://cam.example.duckdns.org`） |
| `cert` / `key` | 链和私钥文件 |
| `data_dir` / `log_dir` | 存储根目录 |
| `concurrency` | 在 `upload/config` 里返回（相机约每 10 秒重读一次） |
| `part_size` | 8 MiB，与相机一致 |
| `skip_ext` | 接受但不落盘的扩展名（默认 `[".lrv"]`） |
| `uploaded_list_mode` | `empty` 或 `finished`（用已组装的媒体回答 `uploaded/list`） |
| `save_requests` | 把原始 API 请求 body 存到 `logs/requests`（可能含 JWT） |

systemd 单元与 sudo 规则：`deploy/systemd/ap2cloud.service` + `ap2cloud.sudoers`。

~~~
sudo useradd -r -s /usr/sbin/nologin ap2cloud
sudo mkdir -p /opt/acepro2-cloud && sudo cp -r fake_cloud deploy/acme/deploy_cert.sh /opt/acepro2-cloud/server/
sudo cp fake_cloud/config.example.json /opt/acepro2-cloud/server/config.json   # 然后编辑
sudo cp deploy/systemd/ap2cloud.service /etc/systemd/system/
sudo cp deploy/systemd/ap2cloud.sudoers /etc/sudoers.d/ap2cloud-restart
sudo systemctl daemon-reload && sudo systemctl enable --now ap2cloud
~~~

从局域网任意主机做健康检查：

~~~
curl -sk --resolve service-cloud-test.insta360.com:443:192.168.1.251 \
     https://service-cloud-test.insta360.com/__status
~~~

## 5. 日常运维

~~~
sudo systemctl status ap2cloud
curl -s http://127.0.0.1:8080/__status                       # 每个媒体的分片进度
curl -s -X POST http://127.0.0.1:8080/__set -d '{"uploaded_list_mode":"finished"}'
curl -s 'http://127.0.0.1:8080/__reack?mediaId=sm-…&itemId=it-…&parts=1056'   # 让相机重传某些分片
curl -s http://127.0.0.1:8080/__apply_skip                   # 按 skip_ext 清理已落盘的文件
python3 server/test_fc.py server/fake_cloud.py               # HTTP 级回归，改过必跑
python3 server/migrate_layout.py --config server/config.json # 一次性：旧的按媒体分目录 → Photo/Video/Live
~~~

**触发备份：** 相机接入你的 Wi-Fi（App 推过凭据，或命令 112），然后在相机/App 里打开「云备份」——
或者跑 `tools/ap2ctl.py toggle`。相机会询问缺失的分片；已完成的媒体不会重发。

**相机卡在「剩 1 项 / 无法连接服务器」：** 见坑 14 —— 在 `__status` 里看 `reack` 条目，
在 `logs/cloud.log` 里看 entrance/report 循环。

**卸载：** `router_teardown.sh`、`systemctl disable --now ap2cloud`、删单元和 sudoers 文件、
删 acme.sh 的 cron 行和 `~/.acme.sh`。
