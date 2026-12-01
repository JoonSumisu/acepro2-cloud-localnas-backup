# 02 · 6666 控制通道

[← 总览](../../README.zh-CN.md) · [English](../en/02-protocol.md) · 上一篇：[侦察](01-recon.md) · 下一篇：[TLS 与证书](03-tls-and-certificates.md)

App 通过 Wi-Fi 对相机做的一切都走 **TCP 6666**（AP 模式下相机是 `192.168.42.1`，station
模式下是 DHCP 地址）。BLE 那边用同一套命令编号，只是传输层不同。`tools/ap2ctl.py` 实现了
我们需要的子集。

## 1. 分帧

~~~
frame   : uint32_le 总长度（含这 4 字节本身）  payload
payload : 12 字节头  protobuf body（可为空）

header  : 04 00 00 | uint16_le code | 02 | uint24_le seq | 80 | 00 00
          0  1  2    3  4          5    6  7  8           9    10 11
~~~

* **握手：** 发 payload `06 00 00 73 79 4E 63 65 4E 64 69 6E 53`（`06 00 00` + ASCII
  `syNceNdinS`，13 字节，所以长度前缀是 17）。相机回 16 字节：`06 00 00 06 00 00` + 同一个 magic。
* **Keepalive：** payload `05 00 00`。大约 10 秒没有帧相机就断开；它自己每隔几秒也会发，
  不用回，发自己的就行。
* **响应**会带同样的命令码和序号；body 是 protobuf。OK/错误状态具体在头的哪个字节我们
  没有钉死 —— `ap2ctl.py` 会打印原始帧，自己看（成功的 SET 161 回 body `08 01`，被拒绝的回
  错误 body）。通知用别的命令码（`8250`、`8288`、`8203`、`8279`……），不请自来。
* 序号会被回显；一条连接可以发很多命令。

## 2. 云备份命令

| 码 | 名称 | body | 说明 |
|---|---|---|---|
| **160** | GET_CLOUD_STORAGE_UPLOAD_STATUS | – | 返回 `CloudStorageUploadStatus`：field 1 = 上传参数，field 6 = 64 位大小。 |
| **161** | SET_CLOUD_STORAGE_UPLOAD_STATUS | `field1 { field1 = value }` | value 0 = 只改设置，1 = 开始上传，2/4 = 停止。裸 `08 01` 会被 **400 拒绝** —— 值必须放在嵌套消息里。 |
| **162** | GET_CLOUD_STORAGE_BIND_STATUS | – | field 1 = 嵌套的绑定状态 {1 is_bound, 6 device_sn, 7 device_name, 已绑定时 8 = 1}。 |
| **163** | SET_CLOUD_STORAGE_BIND_STATUS | protobuf | 我们试过的 body 全部 400。绑定由 App 完成，假云不需要。 |
| **112** | SET_WIFI_CONNECTION_INFO | Wi-Fi 凭据 | 把相机切到 station 模式；App 在开云功能之前也会先发它。 |
| 1 / 2 | START / STOP_LIVE_STREAM | `StartLiveStream{…, is_for_live}` | RTMP；见 insta360ctl 文档。 |

**上传参数消息**（160 和 161 相同，用 `tools/pbfields.py` 从固件 2.0.51 的 protobuf-c 描述符解出）：

| 字段 | 名称 | 类型 |
|---|---|---|
| 1 | upload_status | enum（0 只改设置，1 开始，2/4 停止） |
| 2 / 3 | total_num / current_num | uint32（待传 / 已完成数量） |
| 4 | is_auto_upload_flag | bool |
| 5 | is_delete_after_upload_flag | bool（此固件无效 —— 见 01） |
| 6 | upload_size | float |
| 7 | upload_session_id | string |

### 一次真实交换

~~~
-> handshake  06 00 00 "syNceNdinS"
<- 06 00 00 06 00 00 "syNceNdinS"
-> 160 (seq 1)
<- 160 (seq 1) body 0a13 0801 1000 1800 2000 2800 31 00000000c033f540
                 \_____/ field 1 = 上传参数：status=1, total=0, current=0, auto=0, delete=0
                                                              \_______/ field 6 = size (fixed64)
-> 161 body 0a02 0800   (只改设置，值 0)
<- 161 body 0801
-> 161 body 0a02 0801   (开始上传)
<- 161 body 0801
<- 8288 body 0802       (通知：上传进行中)
<- 8250 body 0800       (通知：参数变化)
~~~

SET 161 回的 `08 01` 是把 upload_status 的值放在嵌套字段里回显；`ap2ctl.py` 在通用解码
旁边打印原始 hex，所以这里不需要背 schema。

## 3. 用工具

~~~
python3 tools/ap2ctl.py --host 192.168.42.1 status      # GET 160 解码
python3 tools/ap2ctl.py --host 192.168.42.1 bind        # GET 162 解码
python3 tools/ap2ctl.py --host 192.168.42.1 wifi        # GET 113：保存的 SSID + 密码（小心处理）
python3 tools/ap2ctl.py --host 192.168.42.1 toggle      # 161 关，等 4 秒，161 开，然后打印通知
python3 tools/ap2ctl.py --host 192.168.42.1 raw --code 160 --body "" --listen 3
python3 tools/ap2ctl.py --host 192.168.42.1 listen --seconds 60
~~~

`toggle` 就是「现在开始备份」按钮：相机重新扫待传列表，然后开始 [04](04-cloud-upload-protocol.md)
里的上传流程。

## 4. 备注

* `160` 的 `total_num` 在相机扫卡期间增长（我们这里是 233），`current_num` 在备份中上升；
  field 6 在上传开始后变成一个大小值。
* 相机在没有 Insta360+ 绑定的情况下会不会开始备份，没有测过；我们这次是先用 App 绑定了
  （162 field 1 变 1），之后从不需要重放 163（试过的简单 body 全被拒）。
* `ap2ctl.py` 用通用 protobuf 解码器；除 160/161/162 外只打印字段号和值，不打印 schema 名。
