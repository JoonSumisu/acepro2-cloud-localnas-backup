# acepro2-cloud-localnas-backup

**自建 Insta360 Ace Pro 2 的「云备份」—— 不订阅、不刷机。**

相机的「云备份」功能只跟一个 HTTPS 主机打交道。这个仓库就是你自己来应答那个主机所需的全部：
路由器上的 DNS 重定向、一张相机本来就信任的证书、以及一个会说相机上传协议、把照片和
视频存到自己 NAS 上的小型 Python 服务。

在固件 **2.0.51** 上验证（2026-12）。相机保持原厂状态 —— 设备上什么都没改。

[English](README.md)

## 工作原理

~~~
 camera ── Wi-Fi ──▶ 路由器 (dnsmasq: service-cloud-test.insta360.com → 你的服务器)
                                   │
                                   ▼
                      fake_cloud.py (Python 3 标准库, TLS)
                          ├── 说相机的云 API（config / list / derivatives / entrance）
                          ├── 接收 8 MiB 分片（PUT），校验 Content-MD5，后台组装
                          └── 存储  files/Photo  files/Video  files/Live  +  meta/*.meta.json
~~~

让这件事成立的两个事实（都是读固件发现的 —— 见文档 03 和 05）：

* 相机用它自己的 Mozilla 根证书包校验服务器证书，但校验回调原谅域名不匹配。任何公共信任的
  证书（Let's Encrypt DNS-01）配任何名字都能过。
* 上传协议就是 JSON + 分片 PUT，每片一个 MD5；服务器只需要遵守几条硬规则（数字 `code: 0`、
  url info 里带 `Content-MD5` 头、每片立刻回 200）。

## 你能得到什么

* 在相机上拨一下「云备份」（或用 `tools/ap2ctl.py toggle`）就自动备份卡上所有素材，可续传，
  重活由相机自带的重试逻辑完成。
* 照片一个文件、视频一个文件（低分辨率 `.lrv` 预览收下即丢），实况照片 jpg + mp4 成对，
  文件修改时间 = 拍摄时间。
* 驱动相机 TCP 6666 命令通道的工具、解析 ClientHello 抓包的工具，以及我们在固件镜像上用的
  几个 Ghidra 小助手。

## 快速开始

1. **证书** —— 用 DNS-01 申请一张，装好 acme.sh 的 reload 钩子（[文档 07 §3](docs/zh/07-deployment.md)）。
2. **服务** —— 把 `fake_cloud/` 拷到 `/opt/acepro2-cloud/server`，编辑 `config.json`（`oss_url_base`
   必填），启用 `ap2cloud.service`（[文档 07 §4](docs/zh/07-deployment.md)）。
3. **路由器** —— 用你的地址跑 `deploy/router/openwrt/router_setup.sh`（[文档 07 §2](docs/zh/07-deployment.md)）。
4. 相机：接入你的 Wi-Fi，打开云备份。看 `logs/cloud.log`。

改服务端就跑一遍回归：`python3 fake_cloud/test_fc.py`。

## 文档 —— 一步一步的完整过程

| # | 中文 | English |
|---|---|---|
| 01 | [侦察：相机到底暴露了什么](docs/zh/01-recon.md) | [Reconnaissance: what the camera exposes](docs/en/01-recon.md) |
| 02 | [6666 控制通道](docs/zh/02-protocol.md) | [The 6666 control channel](docs/en/02-protocol.md) |
| 03 | [TLS 与证书：冒充云端需要什么](docs/zh/03-tls-and-certificates.md) | [TLS and certificates](docs/en/03-tls-and-certificates.md) |
| 04 | [云上传协议](docs/zh/04-cloud-upload-protocol.md) | [The cloud upload protocol](docs/en/04-cloud-upload-protocol.md) |
| 05 | [固件分析：规则是怎么学到的](docs/zh/05-firmware-analysis.md) | [Firmware analysis](docs/en/05-firmware-analysis.md) |
| 06 | [坑（按我们踩到的顺序）](docs/zh/06-pitfalls.md) | [Pitfalls](docs/en/06-pitfalls.md) |
| 07 | [部署](docs/zh/07-deployment.md) | [Deployment](docs/en/07-deployment.md) |

## 仓库结构

~~~
fake_cloud/   fake_cloud.py（服务端）· test_fc.py（HTTP 级回归）· migrate_layout.py · config.example.json
tools/        ap2ctl.py（6666 客户端）· tls_probe_server.py · parse_clienthello.py · mkslice.py · xref_scan.py · pbfields.py
deploy/       systemd 单元 + sudoers · acme.sh 部署钩子 · OpenWrt 路由器 安装/卸载/探测 脚本
docs/         en/ 与 zh/ —— 上面的七章
~~~

## 不做的事

* 不改固件、不碰 bootloader、不往相机写任何东西。
* 上传后不删卡上文件（固件自己的「上传后删除」是空函数），也不和 Insta360 真实服务器通信。
* 只实现云备份通道；直播（RTMP）和其它 6666 命令有文档记录，但不在范围内。

## 安全说明

文档 03/05 里描述的「域名不匹配豁免」是相机固件的一个弱点：谁控制了相机所在网络的 DNS，
就能用公共信任的证书截获它的云流量。本项目只在你自己的局域网里依赖它；修复属于厂商。

## 致谢

协议基础来自 [xaionaro-go/insta360ctl](https://github.com/xaionaro-go/insta360ctl)；
固件解包与笔记来自 [b00t3r/acepro2-motion](https://github.com/b00t3r/acepro2-motion)。
证书由 [Let's Encrypt](https://letsencrypt.org/) 签发；DNS-01 用 [acme.sh](https://acme.sh)
（可选：[DuckDNS](https://www.duckdns.org/) 的免费域名）。

Insta360 与 Ace Pro 是 Arashi Vision Inc. 的商标。这是一个独立的非官方项目。

## 许可证

MIT —— 见 [LICENSE](LICENSE)。
