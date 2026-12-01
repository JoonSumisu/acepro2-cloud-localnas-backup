# 05 · 固件分析：规则是怎么学到的

[← 总览](../../README.zh-CN.md) · [English](../en/05-firmware-analysis.md) · 上一篇：[上传协议](04-cloud-upload-protocol.md) · 下一篇：[坑](06-pitfalls.md)

黑盒探测告诉我们相机*拒绝*了我们的证书，但没说*为什么*。答案全在应用镜像里。这一页是方法
加上我们找到的具体函数，方便你在别的固件版本上重做。地址针对 **2.0.51**；都是主应用的虚拟
地址，即 **原始文件偏移 + 0x50000**。

## 1. 解包

[b00t3r/acepro2-motion](https://github.com/b00t3r/acepro2-motion) 的 `tools/inspect_firmware.py`
读官方 `.bin`，并一路校验每个校验和：

* 包 = 两个模块（CAM 应用 151.8 MB，MCU 固件块 128 KB），footer `WFNITOPS`：模块数 + 整包 MD5。
* CAM 模块 = 四个载荷，各带 256 字节头（CRC32、版本、构建日期、长度、加载地址）：**主应用**
  （LZ4，20 MB → 65 MB，ThreadX，AArch64，Ambarella CV5）、DSP ROMFS（117 文件）、**系统 ROMFS**
  （367 文件 —— `cacert.pem` 在这里）、设备树 blob。
* 主头里列出的分区槽：BOOTSTRAP、BOOTLOADER、FW_UPDATER、ARM_TRUST_FW、SYS_SW、SECURE、
  SYS_DATA、CALIB、USER_SETTING、DRIVE_A、DRIVE_B、XTB、EXCEPTION_SAVE_LOG、SYS_SETTING。
  bootloader（2.0.50 有，2.0.51 包里没有）比较分区表 + 4 处 0x110 字节的「magic」块，然后启动
  XTB → FW_UPDATER；应用用 `InsMw_FwUpdate_SetBldMagicCode`（0x002fcda0）翻转 A/B 槽。这条路我们
  没再往下走（见 01）。

输出：`extracted/main_threadx.bin`（65,294,085 字节，原始镜像）、ROMFS 文件、带全部偏移的清单。
ROMFS 本身很简单：8 字节头（文件数），然后每项 48 字节名字 + size + offset + CRC32，数据从
0xA000 起按 4 KiB 块放。

## 2. 先看字符串

`strings -n 6 main_threadx.bin` 过滤掉 protobuf 名字，得到一张 3 MB 的应用地图：源文件名
（`app/cloud/ins_app_cloud_api.c`、`rtmp_tls.c`……）、日志格式（`"Response error code: %d"`、
`"failed to load CA cert from %s, ret=%d"`）、端点路径、配置键（`A:\cloud_backup.json`：
`auto_delete`、`battery_shutdown`……）。04 节的大部分内容在我们打开反汇编器之前就已经知道了。

## 3. 找引用字符串的代码

`tools/xref_scan.py` 遍历镜像，解码 `ADRP` 页，再找后面落在字符串偏移上的 `ADD`/`LDR`。典型输出：

~~~
$ python3 tools/xref_scan.py extracted/main_threadx.bin --base 0x50000 --offset 26471128
ADRP+ADD  @0x3f6440  -> string @0x198ead8  "a:/cacert.pem"
~~~

## 4. 反编译

我们通过 REA MCP 工具用 Ghidra，但镜像是原始 blob，Ghidra 需要有东西可加载。`tools/mkslice.py`
把 blob 的一段包成带正确基址的 ET_EXEC ELF64：

~~~
python3 tools/mkslice.py extracted/main_threadx.bin 0x3a6440 0x3a6440 0x2000 --out cacert.elf
# -> entry VA 0x3f6440 ；在 Ghidra 里加载（AArch64，小端）并分析
~~~

两个坑：ELF 头本身占字节（我们把段填充到 0x1000，地址才准），切片必须按**原始偏移**做 ——
传 VA 进去入口会高出 0x50000，Ghidra 报 "No procedure exists at the requested address"。

## 5. 发现了什么

### 5.1 CA bundle

`a:/cacert.pem` = 系统 ROMFS 文件，215,902 字节，137 张 Mozilla 根证书（bundle 日期 2023-05-30：
ISRG Root X1/X2、USERTrust、GTS、GlobalSign、DigiCert、Amazon、Baltimore……）。加载器在
**0x3f6440**：`stat` → `malloc(size+1)` → `fopen "rb"` → `fread` → 补 NUL →
`strstr "-----BEGIN CERTIFICATE-----"` → `memmove` 去头。**没有哈希、没有长度检查、没有签名**
—— 在改过的固件上这是改一个文件的事。

### 5.2 TLS 上下文是怎么配置的

| 函数（VA） | 角色 |
|---|---|
| 0x128e440 | 通用 TLS 上下文工厂 `(conf, endpoint, transport, has_ca)`：calloc、`mbedtls_ssl_init`、CTR_DRBG、`ssl_config_init/defaults`、`ssl_setup`；然后 `has_ca == 0` 时 `authmode = VERIFY_NONE`，否则 `authmode = REQUIRED` + 自定义校验回调 |
| 0x128f760 / 0x128f740 | "ECC enabled" 和 "RSA only" 两个创建器（日志 `[HTTPS] TLS config loaded` / `cacert.pem not available`）—— 都带着 CA 调工厂，所以**云客户端 = REQUIRED + 回调** |
| 0x128df40 | **那个回调**：`if (*flags != 4) return 0; *flags = 0; return 0;` —— 只原谅 `BADCERT_CN_MISMATCH`（0x04） |
| 0x12d7680 | `mbedtls_ssl_verify_cert`：hostname = `ssl+0x1b0`（由 SNI 设置），链 = `conf+0xd8`，profile `conf+0xc8`，回调 `conf+0x70/+0x78` |
| 0x12d7560 | `mbedtls_ssl_check_cert_usage`（keyUsage / extKeyUsage → flags 0x800 / 0x1000） |
| 0x12d27e0 | `mbedtls_ssl_conf_authmode` —— 镜像里只有三个调用者：RTMPS init（2）、工厂的无 CA 分支（0）、工厂的 CA 分支（2） |
| 0x233940 | RTMPS 客户端（`rtmp_tls.c`）：仅 TLS 1.3，authmode 2，回调 **0x2305e0 清掉所有 flag** —— 接受任何证书（日志 "RTMPS initialized (TLS 1.3, cert verify: REQUIRED, CN tolerance: ON)"） |

2.0.51 的 `conf` 布局：authmode +0xA，f_vrfy +0x70，p_vrfy +0x78，profile +0xC8，ca_chain +0xD8，
ca_crl +0xE0。

### 5.3 云客户端的解析器

| 函数（VA） | 它坚持什么 |
|---|---|
| ≈0x432280 `parse_uploading_list_json` | `code` 必须是 cJSON number 类型（0x432394 处 `ldr w23,[x0,#40]` 取值，必须为 0），`data` 是数组 |
| 0x435c68 `parse_url_info_json` | 条目含 url / method / headers；`Content-Length` 头跳过（0x436908）；`**Content-MD5**` 头 → `oss_url_info[3]`（0x43680c）；其它头全丢 |
| 0x4378c0 `sprintf_httpc_put_oss_req_payload` | 先比较参数是否为 NULL；md5 为 NULL 就在还没开 socket 之前跳到 0x437a20 的错误分支 |
| 0x439080 `upload_file` | 用 method、host、uri、md5（来自 [3]）和 length 调构造器 |
| 0x4126a0 `Ins_Cloud_Mng_Delete_Files_This_Round` | 「上传后删除」例程；底下的文件删除是个桩，只打日志 "Cloud delete disabled" |

你会遇到的两个错误的日志串：`"Response error code: %d"`（0x199db90，0x4324e4 引用）和
`"Invalid or missing concurrency field"`（0x199d750，0x430bf8 引用）。

### 5.4 Protobuf 描述符

命令 body 是 protobuf-c 消息；字段描述符以 48 字节 `ProtobufCFieldDescriptor` 数组的形式躺在
镜像里。`tools/pbfields.py` 打印它们：

~~~
$ python3 tools/pbfields.py extracted/main_threadx.bin --base 0x50000 --name CloudStorageUploadParams
1 upload_status            INT32    OPTIONAL
2 total_num                UINT32   OPTIONAL
…
~~~

02 里的 160/161 字段表就是这么来的（DeleteFiles 消息也一样，万一你用得上）。

## 6. 试过又放弃的

* `svc_auto_run.ash`：应用里有一个服务模式脚本钩子（字符串 0x02477158，函数 0x01617000 →
  shell 0x00dcdf40）。在卡根放脚本在 2.0.51 上没有任何反应；网络路径已经够用，我们到此为止。
* 刷改过的镜像：原则上可行（我们追过的 loader 路径只有 MD5/CRC32；boot ROM 的检查未知；
  社区固件能启动），但恢复只有 UART。不值得拿相机冒险。
