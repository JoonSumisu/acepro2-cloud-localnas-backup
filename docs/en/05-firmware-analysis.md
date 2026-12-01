# 05 · Firmware analysis: how we learned the rules

[← Overview](../../README.md) · [中文](../zh/05-firmware-analysis.md) · Previous: [the upload protocol](04-cloud-upload-protocol.md) · Next: [pitfalls](06-pitfalls.md)

Black-box probing told us *that* the camera rejected our certificate, not *why*. The answers
were all in the application image. This page is the method plus the specific functions we
found, so you can repeat it on another firmware version. Addresses are for **2.0.51**; they are
virtual addresses of the main application, i.e. **raw file offset + 0x50000**.

## 1. Unpack

`tools/inspect_firmware.py` from [b00t3r/acepro2-motion](https://github.com/b00t3r/acepro2-motion)
takes the official `.bin` and verifies every checksum on the way:

* Package = two modules (CAM application 151.8 MB, MCU blob 128 KB) with a `WFNITOPS` footer:
  module count + MD5 over the whole package.
* CAM module = four payloads, each with a 256-byte header (CRC32, version, build date, length,
  load address): the **main application** (LZ4, 20 MB → 65 MB, ThreadX, AArch64, Ambarella CV5),
  a DSP ROMFS (117 files), a **system ROMFS** (367 files - this is where `cacert.pem` lives) and
  a device tree blob.
* Partition slots named in the main header: BOOTSTRAP, BOOTLOADER, FW_UPDATER, ARM_TRUST_FW,
  SYS_SW, SECURE, SYS_DATA, CALIB, USER_SETTING, DRIVE_A, DRIVE_B, XTB, EXCEPTION_SAVE_LOG,
  SYS_SETTING. The bootloader (present in 2.0.50, absent from the 2.0.51 package) compares a
  0x110-byte "magic" block at partition table + 4 and then boots XTB → FW_UPDATER; the
  application flips the A/B slot with `InsMw_FwUpdate_SetBldMagicCode` (0x002fcda0). We did not
  go further down this road (see 01).

Output: `extracted/main_threadx.bin` (65,294,085 bytes, the raw image), the ROMFS files, and a
manifest with every offset. The ROMFS itself is simple: 8-byte header (file count), then
48-byte names + size + offset + CRC32 per entry, data from 0xA000 in 4 KiB blocks.

## 2. Strings first

`strings -n 6 main_threadx.bin` with protobuf names filtered out gives a 3 MB map of the
application: source file names (`app/cloud/ins_app_cloud_api.c`, `rtmp_tls.c`, …), log formats
(`"Response error code: %d"`, `"failed to load CA cert from %s, ret=%d"`), endpoint paths,
config keys (`A:\cloud_backup.json`: `auto_delete`, `battery_shutdown`, …). Most of section 04
was known before we opened a disassembler.

## 3. Find the code that references a string

`tools/xref_scan.py` walks the image, decodes `ADRP` pages and looks for a following
`ADD`/`LDR` that lands on the string's offset. Typical output:

~~~
$ python3 tools/xref_scan.py extracted/main_threadx.bin --base 0x50000 --offset 26471128
ADRP+ADD  @0x3f6440  -> string @0x198ead8  "a:/cacert.pem"
~~~

## 4. Decompile

We used Ghidra through the REA MCP tools, but the image is a raw blob and Ghidra needs
something to load. `tools/mkslice.py` wraps a region of the blob into an ET_EXEC ELF64 with the
right base:

~~~
python3 tools/mkslice.py extracted/main_threadx.bin 0x3a6440 0x3a6440 0x2000 --out cacert.elf
# -> entry VA 0x3f6440 ; load in Ghidra (AArch64, little endian) and analyse
~~~

Two traps: the ELF header itself occupies bytes (we pad the segment to 0x1000 so the addresses
stay exact), and the slice must be built from **raw offsets** - passing a VA gives an entry
point 0x50000 too high and Ghidra says "No procedure exists at the requested address".

## 5. What we found

### 5.1 The CA bundle

`a:/cacert.pem` = system ROMFS file, 215,902 bytes, 137 Mozilla roots (bundle dated 2023-05-30:
ISRG Root X1/X2, USERTrust, GTS, GlobalSign, DigiCert, Amazon, Baltimore, …). Loader at
**0x3f6440**: `stat` → `malloc(size+1)` → `fopen "rb"` → `fread` → NUL-terminate →
`strstr "-----BEGIN CERTIFICATE-----"` → `memmove` to trim the header. **No hash, no length
check, no signature** - on a modified firmware this is a one-file change.

### 5.2 How the TLS contexts are configured

| Function (VA) | Role |
|---|---|
| 0x128e440 | generic TLS context factory `(conf, endpoint, transport, has_ca)`: calloc, `mbedtls_ssl_init`, CTR_DRBG, `ssl_config_init/defaults`, `ssl_setup`; then `authmode = VERIFY_NONE` if `has_ca == 0`, else `authmode = REQUIRED` + custom verify callback |
| 0x128f760 / 0x128f740 | "ECC enabled" and "RSA only" creators (log `[HTTPS] TLS config loaded` / `cacert.pem not available`) - both call the factory with the CA, so the **cloud client = REQUIRED + callback** |
| 0x128df40 | **the callback**: `if (*flags != 4) return 0; *flags = 0; return 0;` - only `BADCERT_CN_MISMATCH` (0x04) is forgiven |
| 0x12d7680 | `mbedtls_ssl_verify_cert`: hostname = `ssl+0x1b0` (set via SNI), chain = `conf+0xd8`, profile `conf+0xc8`, callback `conf+0x70/+0x78` |
| 0x12d7560 | `mbedtls_ssl_check_cert_usage` (keyUsage / extKeyUsage → flags 0x800 / 0x1000) |
| 0x12d27e0 | `mbedtls_ssl_conf_authmode` - only three callers in the image: RTMPS init (2), the factory's no-CA branch (0), the factory's CA branch (2) |
| 0x233940 | RTMPS client (`rtmp_tls.c`): TLS 1.3 only, authmode 2, callback **0x2305e0 clears every flag** - accepts any certificate (log: "RTMPS initialized (TLS 1.3, cert verify: REQUIRED, CN tolerance: ON)") |

`conf` layout for 2.0.51: authmode at +0xA, f_vrfy +0x70, p_vrfy +0x78, profile +0xC8,
ca_chain +0xD8, ca_crl +0xE0.

### 5.3 The cloud client parsers

| Function (VA) | What it insists on |
|---|---|
| ≈0x432280 `parse_uploading_list_json` | `code` of cJSON type number (the value is loaded with `ldr w23,[x0,#40]` at 0x432394 and must be 0), `data` an array |
| 0x435c68 `parse_url_info_json` | entries with url / method / headers; `Content-Length` header skipped (0x436908); `**Content-MD5**` header → `oss_url_info[3]` (0x43680c); every other header dropped |
| 0x4378c0 `sprintf_httpc_put_oss_req_payload` | compares its arguments against NULL first; a NULL md5 jumps to the error path at 0x437a20 before any socket exists |
| 0x439080 `upload_file` | calls the builder with method, host, uri, md5 (from [3]) and length |
| 0x4126a0 `Ins_Cloud_Mng_Delete_Files_This_Round` | the "delete after upload" routine; the file delete underneath is a stub that logs "Cloud delete disabled" |

Log strings for the two errors you will meet: `"Response error code: %d"` (0x199db90, referenced
at 0x4324e4) and `"Invalid or missing concurrency field"` (0x199d750, referenced at 0x430bf8).

### 5.4 Protobuf descriptors

Command bodies are protobuf-c messages; the field descriptors sit in the image as 48-byte
arrays of `ProtobufCFieldDescriptor`. `tools/pbfields.py` prints them:

~~~
$ python3 tools/pbfields.py extracted/main_threadx.bin --base 0x50000 --name CloudStorageUploadParams
1 upload_status            INT32    OPTIONAL
2 total_num                UINT32   OPTIONAL
…
~~~

That is where the 160/161 field table in 02 came from (and the DeleteFiles message, in case
you ever need it).

## 6. Things we tried and dropped

* `svc_auto_run.ash`: the application contains a service-mode script hook (string 0x02477158,
  function 0x01617000 → shell 0x00dcdf40). Putting a script on the card root did nothing on
  2.0.51; we stopped there because the network path was enough.
* Flashing a modified image: feasible in principle (only MD5/CRC32 in the loader path we
  traced; the boot ROM's checks unknown; the community build boots) but the recovery story is
  UART-only. Not worth the camera.
