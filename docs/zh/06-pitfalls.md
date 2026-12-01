# 06 · 坑（按我们踩到的顺序）

[← 总览](../../README.zh-CN.md) · [English](../en/06-pitfalls.md) · 上一篇：[固件分析](05-firmware-analysis.md) · 下一篇：[部署](07-deployment.md)

每一条都花过真时间。症状 → 原因 → 怎么办。

### 网络观测

1. **开始抓包后相机「不解析」云域名。** 我们从桥接的 WSL2 主机对网关做了 ARP 欺骗；路由器邻居表
   把相机 IP 指向了笔记本，DNS 回包死在那里。→ 在网关上抓（`tcpdump -i br-lan`），永远不要在
   局域网内部毒化网关。
2. **劫持 DNS 后相机每 2 秒发一个 SYN，别的没有。** 目标 IP 上 443 没人监听。相机重试十次后
   空闲；不会回退到 HTTP 或别的名字。→ 先把 TLS 监听起好*再*改 DNS。
3. **`openssl s_server` 客户端报 `verify error 20/21`。** `-cert` 只加载叶子。→ 加
   `-cert_chain fullchain.pem`。
4. **s_server 在第一条连接后退出**（`-naccept 1`），相机下一次连到的是关闭的端口。→ 套循环
   （`hijack_probe.sh` 就是）。
5. **56 条连接，ClientHello 应答了，相机 ACK 后走人。** CN 和 SAN 都对的自签证书：固件用它
   自己的 bundle 校验链，只原谅域名不匹配。→ 公共信任的证书，DNS-01（03）。
6. **WSL2 上 `lsusb` 是空的。** USB 设备没透传；用 `usbipd attach` 或在 Windows 侧看描述符。
   （本项目用不着 —— USB 只是大容量存储。）

### OpenWrt 的怪癖

7. **路由器上的后台进程随 ssh 会话结束而消失**（busybox `sh` 下 `nohup` 救不了）。→ 从主机
   端保持 ssh 会话，或用 `setsid` 并把 stdin/stdout 重定向到文件。
8. **没有 `timeout`，`sleep 0.5` 非法**（busybox）。→ 用 `pidof`/`kill` 和整数秒。
9. **别名 IP 和 NAT 规则重启后消失** —— 它们是临时的 `ip addr add` 和 `iptables` 命令。→ 用
   uci（`network.ap2alias`）和 `/etc/nftables.d/` 下的 nft 文件持久化（07）。

### 6666 通道

10. **SET 161 对 `08 01` 回 400。** 值必须放在 field 1 里：`0a 02 08 01`。
11. **备份期间 App「连不上」。** 相机上传时不处理 6666 命令（握手和 keepalive 正常）。等，
    或者把开关关掉。

### 假云

12. **请求来了，相机日志 "Response error code"，别的没有。** `code` 必须是 JSON **数字** 0；
    `"0"` 或缺键会被 cJSON 类型检查拒绝（05）。
13. **entrance 应答了，但相机从不连 PUT URL** —— 没有 DNS、没有 SYN。url info 里缺 `Content-MD5`
    头；PUT 构造器在开 socket 之前就因为 md5 为 NULL 退出了。→ 把 entrance query 里的 `sign`
    原样作为该头回过去。
14. **一个超大视频在服务器上传完了，相机却显示「无法连接服务器」、1 项永远待传。** 我们在
    PUT 请求里同步拼了 1056 片（2 分 10 秒）；相机 ~3 秒超时，没拿到那一片的响应。→ 记录
    分片、立刻回 200、后台线程组装；相机再问时，把 200 没送达的分片列为*未完成*，重传来了只
    重新确认（`reack`）。
15. **少数 PUT 截断**（约 10,000 次里 11 次）。相机发现交换失败后约 1.6 秒重发同一片，完整。
    → 覆盖，别拒绝。
16. **一次部署后所有 entrance 都 500。** `fake_cloud.py` 里的文本替换锚在不唯一的行上，覆盖了
    别的 handler。→ 编辑锚在 `def` 行，每次改动后跑 `test_fc.py`（HTTP 级往返）。
17. **文件修改时间快 8 小时。** 相机的 `shootTime` 是「本地墙钟按 UTC 编码」。→ 从文件名取时间，
    按服务器时区换算。
18. **为了省盘拒绝低分辨率 `.lrv` 文件，条目卡住。** 相机需要每个文件每一片的 ETag。→ 收下
    但丢弃（`skip_ext`）。
19. **`media/uploaded/list` 回空。** 一次性没问题；相机重扫卡后可能再把已完成媒体报上来。→
    `uploaded_list_mode = "finished"` 回已组装的集合。

### 固件

20. **ET_REL ELF 导入 Ghidra 得到 0 个函数。** 镜像是原始 ThreadX blob。→ `mkslice.py`
    （带精确基址的 ET_EXEC）。记住 **VA = raw + 0x50000**；把 VA 当 raw 偏移传会得到
    "No procedure exists at the requested address"。
21. **「上传后删除」标志没用。** 写进了 `cloud_backup.json`，但 2.0.51 的删除例程是桩。卡自己管。
22. **证书续期很容易忘。** 第一张证书是在 WSL 上签的，没有部署钩子。→ 在服务器主机上跑
    acme.sh，`reloadcmd` 校验链（≥ 2 张、≥ 30 天）并重启服务。
