# 03 · TLS 与证书：冒充云端需要什么

[← 总览](../../README.zh-CN.md) · [English](../en/03-tls-and-certificates.md) · 上一篇：[6666 通道](02-protocol.md) · 下一篇：[上传协议](04-cloud-upload-protocol.md)

开关一拨（命令 161），相机对我们唯一的要求就是一个会应答它云端域名的服务器。这一页是
走到那一步的全过程，按我们亲身经历的顺序写，因为每个死胡同你也可能掉进去。

## 1. 先看：相机自己会做什么

在路由器上抓包（`tcpdump -i br-lan host <相机>`），同时打开备份，足迹很小：

* 一个 DNS 查询，直到有答案才停：`service-cloud-test.insta360.com` → CNAME 到国内某 CDN
  （`*.w.cdngslb.com`）→ **TLS 1.3** 连 443，SNI 就是这个域名；
* 里面是 HTTP/1.1（ClientHello 没有 ALPN），每个请求后断开。

### 坑：从桥接的笔记本做 ARP「镜像」

我们最早的抓包是在 WSL2 上用 ARP 中间人脚本镜像相机流量。结果路由器邻居表把相机的 IP
指向了笔记本的 MAC，DNS 回包在那里被丢掉，相机连着好几分钟*完全得不到应答*。我们追了一个
自己制造出来的「相机不解析」bug。**在网关上抓，永远别毒化网关。**

## 2. OpenWrt 上的 DNS 劫持

`/etc/dnsmasq.conf` 加一行（或 `uci add_list dhcp.@dnsmasq[0].address=…`）：

~~~
address=/service-cloud-test.insta360.com/192.168.1.251
~~~

然后 `/etc/init.d/dnsmasq restart`。相机几秒内就拿到了新答案。

* 指向一个没人监听 443 的地址：相机每 2 秒发一个 SYN，十次后放弃，稍后再来一轮。没有回退，
  没有 HTTP。
* 教训：它就是一个带短重试循环的普通 HTTPS 客户端 —— 没什么特别的。

## 3. 自签证书：56 次失败

我们在路由器上跑 `openssl s_server`，证书 CN 是 `service-cloud-test.insta360.com`，SAN 里
还有 `*.insta360.com`。三分多钟反复开关的结果：**56 条连接，一模一样** —— SYN、472 字节
ClientHello、我们发完整 flight、相机 ACK 后再也不发 Finished 也不发 alert。无声拒绝。

这说明相机*会*用某个信任库校验证书链，而且不会告诉你原因。

### 读 ClientHello

`tools/parse_clienthello.py capture.pcap` 不用 Wireshark 就能解：

| 扩展 | 值 | 含义 |
|---|---|---|
| server_name | `service-cloud-test.insta360.com` | 发了 SNI，说明客户端设了 hostname（域名检查是「上膛」的）。 |
| supported_versions | 0x0304, 0x0303 | TLS 1.3 和 1.2。 |
| ALPN | 无 | 只有 HTTP/1.1。 |
| cipher suites | 1303, 1302, 1301, 1304, 1305, cca8, cca9, … | mbedTLS 默认顺序。 |
| groups / signature_algorithms | x25519, secp256r1, secp384r1, … / ecdsa_secp256r1, rsa_pss, … | 还是默认。 |
| status_request、SCT | 无 | 没有 OCSP / CT 检查。 |

换句话说是一个原装 mbedTLS 客户端。行为由固件怎么配置它决定，而这只能从固件里学。

## 4. 问固件（摘要 —— 细节在 05）

* 信任库是系统 ROMFS 里的 `a:/cacert.pem`：137 张 Mozilla 根证书（bundle 日期 2023-05-30）。
  启动时加载，没有哈希或签名检查。
* 通用 TLS 上下文工厂设 `authmode = REQUIRED`，**并且**挂了一个自定义校验回调。回调只清
  一个标志：`MBEDTLS_X509_BADCERT_CN_MISMATCH`（0x04）。其余 —— 未知 CA、过期、用途不对 —— 照样失败。
* 所以：**域名不重要，证书链重要。** 相机 bundle 里任何一个 CA 签的证书，配任何名字都能过。

## 5. 我们真正需要的证书

一张免费的、公共信任的、名字归我们控制的证书。路由器在双层 NAT 后面（没法端口映射），
HTTP-01 没戏，只能 DNS-01：

~~~
# 在 NAS（或任何跑假云的机器）上
curl https://get.acme.sh | sh -s email=you@example.com
~/.acme.sh/acme.sh --issue --dns dns_duckdns -d cam.example.duckdns.org --keylength ec-256
# 写入证书链并重启服务的部署钩子：deploy/acme/deploy_cert.sh
~/.acme.sh/acme.sh --install-cert -d cam.example.duckdns.org --ecc \
  --fullchain-file /opt/acepro2-cloud/server/certs/fullchain.pem \
  --key-file       /opt/acepro2-cloud/server/certs/key.pem \
  --reloadcmd      /opt/acepro2-cloud/server/deploy_cert.sh
~~~

两个各花了一小时的细节：

* `openssl s_server` 用 `-cert` 只加载**叶子证书**；相机拒绝不完整的链（测试客户端看到
  `verify error 20/21`）。一定要加 `-cert_chain fullchain.pem`。
* 一次性的 `s_server -naccept 1` 在第一条连接后就退出；相机每隔几秒就重连，所以要套在循环里
  （探测设置见 `deploy/router/openwrt/hijack_probe.sh`）。

## 6. 成功：相机对「云」说什么

换上真链之后相机完成握手，发出了明文 HTTP/1.1 请求，`tools/tls_probe_server.py` 替我们记了下来：

~~~
GET /cloud/service/camera/upload/config HTTP/1.1
Host: service-cloud-test.insta360.com
Accept: */*
Referer: https://cloud.insta360.com/
x-insta360-sdk-ver: 1.0.0
x-insta360-firmware-ver: v_2.0.5
x-insta360-camera-model: Insta360 Ace Pro 2
User-Agent: insta360/iac3
Authentication: <JWT, HS256, 早已过期>
Connection: Close
~~~

JWT 里有 openId、keyVersion 和一段加密 blob；假云不校验它（但可以记录，用来区分多台相机）。
端点列表和 JSON 形状在 [04](04-cloud-upload-protocol.md)。

## 7. 关于披露

「CN 不匹配豁免」是固件的一个弱点：谁控制了相机所在网络的 DNS，就能用任何一张公共信任的
证书读取并截走它的云流量。我们公开它，是因为项目依赖它，也因为用户有权知道；修复在厂商那边
（钉死域名或 CA）。这里没有任何绕过 Insta360 服务器认证的东西 —— 我们只和相机对话。
