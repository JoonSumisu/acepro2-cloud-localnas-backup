# 01 · Reconnaissance: what the camera exposes

[← Overview](../../README.md) · [中文](../zh/01-recon.md) · Next: [the 6666 control channel](02-protocol.md)

**Goal.** Back up an Insta360 **Ace Pro 2** (firmware **2.0.51**) to my own storage, over Wi-Fi,
without the Insta360+ subscription and without flashing a custom firmware.

This page is the map we wished we had at the start: every interface the camera has, what each one
can and cannot do, and which one we ended up using. Everything below was checked on the device
unless marked otherwise.

## 1. Interfaces

| Interface | What it does | Can we use it for backup? |
|---|---|---|
| **Wi-Fi AP mode** | Camera AP, camera at `192.168.42.1`. The app connects, pulls files over **HTTP 80**, controls over **TCP 6666**. | Yes for manual pulls (HTTP 80 gives ~23 MB/s), but it is client-driven, not "automatic backup". |
| **Wi-Fi station mode** | Camera joins your Wi-Fi (credentials pushed by the app over BLE, or command 112). Same 6666/80 ports on the DHCP address. | Yes; this is how the camera reaches the cloud, and how we reach the camera. |
| **TCP 6666** | Protobuf commands over a tiny custom framing: start/stop live stream, set Wi-Fi, file list, delete files, **cloud backup commands 160–163**, … Same numbering as the BLE command table. | Control plane for our scripts ([02-protocol](02-protocol.md)). |
| **HTTP 80** | File download (DCIM, LRV, logs), exactly what the app uses. | Pull-only. |
| **BLE** | Handshake + provisioning: Wi-Fi credentials, "enable cloud backup", start live stream. | Only needed once; the app does it. |
| **RTMP / RTMPS** | Live streaming to a server of your choice (URL pushed with the live-stream options). | Not for backup; noted in [05-firmware](05-firmware-analysis.md) because of its TLS quirk. |
| **USB-C** | Mass storage only (U-Disk, `VID:PID 070a:4026`, class 08/06/50, 2 endpoints), UVC webcam, card reader, reverse charge, USB mic. **No CDC, no DFU, no vendor interface.** | Copy the card, nothing else. |
| **UART** | On-board pads, `amboot>` console in the bootloader (partition table, boot-from-partition). | Last-resort recovery; needs opening the case. |
| **SD card** | exFAT; files named `IMG_YYYYMMDD_HHMMSS_xxx.jpg`, `VID_…mp4` (+ `_LRV.mp4`), `LIV_…` (jpg + mp4 + LRV). | Source of truth; the camera never deletes after upload on this firmware. |

## 2. Firmware update paths (and why we did not take them)

* The official app updates the camera with a BLE handshake followed by a Wi-Fi transfer of a
  ~150 MB package. There is **no wired or SD-card update path** that we could trigger.
* The package is two modules (CAM application + MCU blob) with a `WFNITOPS` footer and an
  MD5 over the whole package; the CAM payloads (LZ4 main application, DSP ROMFS, system ROMFS,
  device tree) carry 256-byte headers with CRC32 and a load address. We saw only MD5/CRC32 in the
  loader path we traced; whether the boot ROM verifies a signature is unknown, so "any package
  boots" is **not** proven.
* A community build ([b00t3r/acepro2-motion](https://github.com/b00t3r/acepro2-motion)) is
  flashed and working, which proves modified CAM-layer images run. But recovery is unproven
  (UART only, no key combo) and we did not want to risk the camera.
* **Decision: keep the stock firmware and intercept the cloud channel instead.** All
  "modifications" live on the LAN: DNS, a redirect and a TLS server with a certificate the camera
  already trusts.

## 3. The cloud-backup feature

* The camera has an "upload to cloud" setting (Insta360+ subscription, cloud hosted on Alibaba
  Cloud OSS). Commands **160–163** in the 6666 table are its control surface; details in
  [02-protocol](02-protocol.md).
* The official SDK/OSC never covered the Ace series, so we started from two open-source
  references:
  * [xaionaro-go/insta360ctl](https://github.com/xaionaro-go/insta360ctl) - Go implementation of
    BLE + Wi-Fi control with the best public protocol docs (`doc/protocol.md`,
    `doc/ble_protocol.md`). It enumerates command 160–163 but has no schemas for them.
  * [b00t3r/acepro2-motion](https://github.com/b00t3r/acepro2-motion) - firmware unpack/inspect
    tools and reverse-engineering notes for this exact camera.
* Question 1 was therefore: *what does the camera actually do when cloud backup is enabled?* That
  is a network-observation problem, answered in [03-tls-and-certificates](03-tls-and-certificates.md).

## 4. Facts worth knowing before you start

* During an active backup the camera **does not answer 6666 commands** within 10 s (handshake and
  keepalive still work). The app "cannot connect" while a backup runs - that is normal.
* The camera keeps the original files on the card; "delete after upload" is a flag that the
  firmware writes to `A:\\cloud_backup.json` but the delete routine is a stub in 2.0.51.
* A backup session is re-triggered by toggling cloud backup **off → on** (command 161 twice, a few
  seconds apart) or by the app's toggle.
* Host-side details in this repo were developed on WSL2 + an OpenWrt router + a Debian-based NAS.
  Nothing is specific to those; alternatives are listed in [07-deployment](07-deployment.md).
