# 01 · 侦察：相机到底暴露了什么

[← 总览](../../README.zh-CN.md) · [English](../en/01-recon.md) · 下一篇：[6666 控制通道](02-protocol.md)

**目标.** 把一台 Insta360 **Ace Pro 2**（固件 **2.0.51**）的素材备份到自己的存储上，走 Wi-Fi，
不订 Insta360+，也不刷第三方固件。

这一页是我们一开始就想有的那张地图：相机的每个接口、各自能做什么不能做什么、最后用了哪个。
除非特别说明，下面所有内容都在实机上验证过。

## 1. 接口

| 接口 | 作用 | 能用来备份吗？ |
|---|---|---|
| **Wi-Fi AP 模式** | 相机做热点，地址 `192.168.42.1`。App 连上后用 **HTTP 80** 拉文件，用 **TCP 6666** 控制。 | 可以手动拉（HTTP 80 约 23 MB/s），但那是客户端驱动，不是「自动备份」。 |
| **Wi-Fi station 模式** | 相机接入你的 Wi-Fi（凭据由 App 经 BLE 下发，或命令 112）。同样的 6666/80 端口，地址由 DHCP 分配。 | 可以；相机就是这样连云、我们也是这样连相机。 |
| **TCP 6666** | 自定义分帧 + protobuf 命令：开/停直播、设 Wi-Fi、文件列表、删文件、**云备份命令 160–163**……编号与 BLE 命令表一致。 | 脚本的控制面（[02](02-protocol.md)）。 |
| **HTTP 80** | 文件下载（DCIM、LRV、日志），和 App 用的一样。 | 只能拉。 |
| **BLE** | 握手 + 配网：Wi-Fi 凭据、「开启云备份」、开始直播。 | 只在最初需要，App 会做。 |
| **RTMP / RTMPS** | 推直播到自己的服务器（URL 随直播参数下发）。 | 不是备份路径；因其 TLS 怪癖记在 [05](05-firmware-analysis.md)。 |
| **USB-C** | 仅大容量存储（U-Disk，`VID:PID 070a:4026`，class 08/06/50，2 个端点）、UVC 摄像头、读卡器、反向充电、USB 麦克风。**没有 CDC、没有 DFU、没有 vendor 接口。** | 只能拷卡。 |
| **UART** | 板上焊盘，bootloader 里有 `amboot>` 控制台（分区表、从指定分区启动）。 | 最后的恢复手段；要拆机。 |
| **SD 卡** | exFAT；文件名 `IMG_YYYYMMDD_HHMMSS_xxx.jpg`、`VID_…mp4`（+ `_LRV.mp4`）、`LIV_…`（jpg + mp4 + LRV）。 | 素材的源头；这个固件不会在上传后删文件。 |

## 2. 固件升级路径（以及为什么没走）

* 官方 App 升级相机是「BLE 握手 + Wi-Fi 传包」，包约 150 MB。我们**找不到任何有线或 SD 卡
  升级入口**可以触发。
* 包是两个模块（CAM 应用 + MCU 固件块），footer 为 `WFNITOPS` + 整包 MD5；CAM 载荷
  （LZ4 主应用、DSP ROMFS、系统 ROMFS、设备树）各带 256 字节头（CRC32、加载地址）。我们
  追过的 loader 路径里只有 MD5/CRC32；boot ROM 是否验签未知，所以「随便什么包都能启动」
  **并未证实**。
* 社区有一个改过的固件（[b00t3r/acepro2-motion](https://github.com/b00t3r/acepro2-motion)）
  已在实机运行，说明改 CAM 层是可行的。但恢复路径没证实（只有 UART、没有按键组合），
  我们不想拿相机赌。
* **决定：保留原厂固件，改在云通道上做拦截。** 所有「修改」都在局域网里：DNS、一个端口转发、
  一个带相机本来就信任的证书的 TLS 服务。

## 3. 云备份功能

* 相机有「上传到云端」设置（Insta360+ 订阅，云端在阿里云 OSS 上）。6666 命令表里的
  **160–163** 就是它的控制面；细节见 [02](02-protocol.md)。
* 官方 SDK/OSC 从未覆盖 Ace 系列，所以我们从两个开源参考起步：
  * [xaionaro-go/insta360ctl](https://github.com/xaionaro-go/insta360ctl) —— Go 实现的 BLE + Wi-Fi
    控制，公开协议文档最全（`doc/protocol.md`、`doc/ble_protocol.md`）。它列出了 160–163 的命令号，
    但没有 schema。
  * [b00t3r/acepro2-motion](https://github.com/b00t3r/acepro2-motion) —— 针对这台相机的固件解包/
    检查工具与逆向笔记。
* 于是第一个问题是：*打开云备份后相机到底做了什么？* 这是一个网络观测问题，答案在
  [03](03-tls-and-certificates.md)。

## 4. 开始前值得知道的事

* 备份进行中相机**10 秒内不应答 6666 命令**（握手和 keepalive 正常）。App「连不上」是正常现象。
* 相机会保留卡上原片；「上传后删除」只是一个写进 `A:\\cloud_backup.json` 的标志，2.0.51 里删除
  例程是空函数。
* 触发一次备份 = 把云备份**关 → 开**（命令 161 两次，隔几秒）或在 App 里切一次。
* 本仓库的主机侧是在 WSL2 + OpenWrt 路由器 + Debian 系 NAS 上开发的，但不依赖它们；
  替代方案见 [07](07-deployment.md)。
