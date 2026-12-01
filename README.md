# acepro2-cloud-localnas-backup

**Self-hosted "cloud" backup for the Insta360 Ace Pro 2 - no subscription, no firmware flashing.**

The camera's "cloud backup" feature talks to one HTTPS host. This project is everything you need
to answer that host yourself: a DNS redirect on your router, a certificate the camera already
trusts, and a small Python service that speaks the camera's upload protocol and stores your
photos and videos on your own NAS.

Verified on firmware **2.0.51** (2026-12). Works with the stock camera - nothing on the device is
modified.

[中文说明](README.zh-CN.md)

## How it works

~~~
 camera ── Wi-Fi ──▶ router (dnsmasq: service-cloud-test.insta360.com → your server)
                                   │
                                   ▼
                      fake_cloud.py (Python 3 stdlib, TLS)
                          ├── speaks the camera's cloud API (config / list / derivatives / entrance)
                          ├── receives 8 MiB parts (PUT), verifies Content-MD5, assembles in the background
                          └── stores  files/Photo  files/Video  files/Live  +  meta/*.meta.json
~~~

The two facts that make it possible (both found by reading the firmware - see docs 03 and 05):

* The camera validates the server certificate against its own Mozilla root bundle, but its
  verify callback forgives hostname mismatches. Any publicly trusted certificate (Let's Encrypt
  via DNS-01) works for any name.
* The upload protocol is plain JSON + multipart PUT with an MD5 per part; the server only has to
  follow a few strict rules (numeric `code: 0`, a `Content-MD5` header in the url info, immediate
  200 per part).

## What you get

* Automatic backup of everything on the card when you flip "cloud backup" on the camera (or with
  `tools/ap2ctl.py toggle`), resumable, with the camera's own retry logic doing the heavy lifting.
* One file per photo, one per video (the low-resolution `.lrv` previews are accepted and dropped),
  live photos as jpg + mp4 pairs, modification time = shooting time.
* Tools to drive the camera's TCP 6666 command channel, inspect a ClientHello capture, and the
  small Ghidra helpers we used on the firmware image.

## Quick start

1. **Certificate** - get one with DNS-01 and install acme.sh's reload hook ([docs 07 §3](docs/en/07-deployment.md)).
2. **Service** - copy `fake_cloud/` to `/opt/acepro2-cloud/server`, edit `config.json` (`oss_url_base`
   is mandatory), enable `ap2cloud.service` ([docs 07 §4](docs/en/07-deployment.md)).
3. **Router** - run `deploy/router/openwrt/router_setup.sh` with your addresses ([docs 07 §2](docs/en/07-deployment.md)).
4. On the camera: join your Wi-Fi, switch cloud backup on. Watch `logs/cloud.log`.

Run the regression suite any time you touch the server: `python3 fake_cloud/test_fc.py`.

## Documentation - the whole story, step by step

| # | English | 中文 |
|---|---|---|
| 01 | [Reconnaissance: what the camera exposes](docs/en/01-recon.md) | [侦察：相机到底暴露了什么](docs/zh/01-recon.md) |
| 02 | [The 6666 control channel](docs/en/02-protocol.md) | [6666 控制通道](docs/zh/02-protocol.md) |
| 03 | [TLS and certificates: what it takes to impersonate the cloud](docs/en/03-tls-and-certificates.md) | [TLS 与证书：冒充云端需要什么](docs/zh/03-tls-and-certificates.md) |
| 04 | [The cloud upload protocol](docs/en/04-cloud-upload-protocol.md) | [云上传协议](docs/zh/04-cloud-upload-protocol.md) |
| 05 | [Firmware analysis: how we learned the rules](docs/en/05-firmware-analysis.md) | [固件分析：规则是怎么学到的](docs/zh/05-firmware-analysis.md) |
| 06 | [Pitfalls (in the order we hit them)](docs/en/06-pitfalls.md) | [坑（按我们踩到的顺序）](docs/zh/06-pitfalls.md) |
| 07 | [Deployment](docs/en/07-deployment.md) | [部署](docs/zh/07-deployment.md) |

## Repository layout

~~~
fake_cloud/   fake_cloud.py (the server) · test_fc.py (HTTP-level regression) · migrate_layout.py · config.example.json
tools/        ap2ctl.py (6666 client) · tls_probe_server.py · parse_clienthello.py · mkslice.py · xref_scan.py · pbfields.py
deploy/       systemd unit + sudoers · acme.sh deploy hook · OpenWrt router setup/teardown/probe scripts
docs/         en/ and zh/ - the seven chapters above
~~~

## What it does not do

* No firmware modification, no bootloader work, nothing is written to the camera.
* It does not delete files on the card after upload (the firmware's own "delete after upload" is a
  stub) and it does not talk to Insta360's real servers.
* Only the cloud-backup channel is implemented; live streaming (RTMP) and the other 6666 commands
  are documented but out of scope.

## Security note

The hostname-mismatch tolerance described in docs 03/05 is a weakness in the camera firmware:
anyone who controls DNS on the camera's network can intercept its cloud traffic with a publicly
trusted certificate. This project relies on it on a LAN you own; the fix belongs to the vendor.

## Credits

Protocol foundations from [xaionaro-go/insta360ctl](https://github.com/xaionaro-go/insta360ctl);
firmware unpacking and notes from [b00t3r/acepro2-motion](https://github.com/b00t3r/acepro2-motion).
Certificates by [Let's Encrypt](https://letsencrypt.org/); DNS-01 via [acme.sh](https://acme.sh)
(optional: a free name from [DuckDNS](https://www.duckdns.org/)).

Insta360 and Ace Pro are trademarks of Arashi Vision Inc. This is an independent, unofficial
project.

## License

MIT - see [LICENSE](LICENSE).
