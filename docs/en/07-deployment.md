# 07 · Deployment

[← Overview](../../README.md) · [中文](../zh/07-deployment.md) · Previous: [pitfalls](06-pitfalls.md)

Three pieces, all on your own LAN: a **DNS redirect** on the router, a **TLS endpoint** the
router forwards to, and the **fake cloud** service itself. Everything below is what runs today
(generalised to example addresses), followed by the alternatives and the day-to-day commands.

## 1. Architecture

~~~
 camera (Wi-Fi station) ── DHCP ──▶ router 192.168.1.1 (OpenWrt, dnsmasq + fw4)
                                      │ address=/service-cloud-test.insta360.com/192.168.1.251
                                      │ address=/cam.example.duckdns.org/192.168.1.251
                                      │ alias 192.168.1.251 on br-lan, DNAT :443 → NAS :8443 (+SNAT)
                                      ▼
                                   NAS 192.168.1.10:8443  ◀── ap2cloud.service (fake_cloud.py, Python 3 stdlib only)
                                                            certs/fullchain2.pem (Let's Encrypt, DNS-01 via acme.sh)
~~~

Why the alias + redirect dance: the camera always connects to **port 443**, twice - once for the
API host and once for the PUT URL (`oss_url_base`), which must be an `https://` URL on a name
that resolves. Our NAS already had nginx on 80/443, so the service listens on 8443 and the
router's nft rules make `192.168.1.251:443` look like the service. If your host has 443 free,
point both DNS entries straight at it and skip the nft part.

## 2. Router (OpenWrt / OpenWrt-based)

`deploy/router/openwrt/router_setup.sh` does all of it over ssh:

~~~
ROUTER_SSH=root@192.168.1.1 LAN_IFACE=br-lan ALIAS_IP=192.168.1.251 \
BACKEND_IP=192.168.1.10 BACKEND_PORT=8443 CERT_DOMAIN=cam.example.duckdns.org \
sh deploy/router/openwrt/router_setup.sh
~~~

What it configures (all persistent):

| Piece | Where | Check |
|---|---|---|
| DNS answers | `uci dhcp`: `address=/service-cloud-test.insta360.com/<alias>` and `address=/<cert domain>/<alias>` | `nslookup service-cloud-test.insta360.com 192.168.1.1` |
| Alias address | `uci network.ap2alias` (static on br-lan) added to the `lan` firewall zone | `ip addr show br-lan` |
| DNAT / SNAT | `/etc/nftables.d/20-ap2cloud.nft`: `dstnat` rule `iifname br-lan ip daddr <alias> tcp dport 443 dnat to <backend>:<port>`, `srcnat` rule `oifname br-lan ip daddr <backend> tcp dport <port> snat to <alias>` | `nft list chain inet fw4 dstnat` |

`router_teardown.sh` removes all of it. `hijack_probe.sh` is the *observation* variant from
03: only the DNS line plus a tcpdump, no redirect - use it to see the ClientHello before you
have a server.

Other routers: anything that lets you override one DNS record (Pi-hole, AdGuard Home, dnsmasq)
and either forward 443 or let the service host own 443 works.

## 3. Certificate

Let's Encrypt via DNS-01, issued **on the server host** so renewal can restart the service:

~~~
curl https://get.acme.sh | sh -s email=you@example.com
export DuckDNS_Token=…            # or the API variables of your DNS provider
~/.acme.sh/acme.sh --issue --dns dns_duckdns -d cam.example.duckdns.org --keylength ec-256
~/.acme.sh/acme.sh --install-cert -d cam.example.duckdns.org --ecc \
  --fullchain-file /opt/acepro2-cloud/server/certs/fullchain.pem \
  --key-file       /opt/acepro2-cloud/server/certs/key.pem \
  --reloadcmd      /opt/acepro2-cloud/server/deploy_cert.sh
~~~

`deploy/acme/deploy_cert.sh` (the reload command) normalises the chain, refuses to deploy fewer
than 2 certificates or fewer than 30 days of validity, checks that the key matches, writes
`certs/fullchain2.pem` atomically, restarts the service through a password-less sudo rule and
finally compares the served leaf with the file. acme.sh installs a daily cron entry by itself.

The camera's bundle is from 2023; any current Let's Encrypt chain (ISRG Root X1/X2, or the
USERTrust cross-sign) is in it.

## 4. The service

`fake_cloud/fake_cloud.py` is a single-file Python 3 HTTP server with TLS from the standard
library - no pip packages. Layout under `/opt/acepro2-cloud`:

~~~
server/   fake_cloud.py  test_fc.py  migrate_layout.py  config.json  deploy_cert.sh  certs/
files/    Photo/  Video/  Live/        ← IMG_*.jpg · VID_*.mp4 · LIV_* jpg + mp4 pairs
meta/     <file>.meta.json             ← mediaId, itemId, per-part MD5, shoot time
parts/    raw 8 MiB parts while an item is in flight (deleted after assembly)
logs/     cloud.log  requests/*.json   ← request log and raw API bodies
state/    state.json                   ← localMediaId → mediaId/itemId/part progress/path
~~~

`config.json` (see `fake_cloud/config.example.json`):

| Key | Meaning |
|---|---|
| `https_port` / `http_port` | TLS listener for the camera; plain-HTTP admin port (status/set/reack) |
| `oss_url_base` | **required**; public `https://` base the camera PUTs parts to (`https://cam.example.duckdns.org`) |
| `cert` / `key` | chain and key files |
| `data_dir` / `log_dir` | storage roots |
| `concurrency` | returned in `upload/config` (camera re-reads it every ~10 s) |
| `part_size` | 8 MiB, matching the camera |
| `skip_ext` | extensions accepted but not written (default `[".lrv"]`) |
| `uploaded_list_mode` | `empty` or `finished` (answer `uploaded/list` with assembled media) |
| `save_requests` | store raw API request bodies under `logs/requests` (may contain the JWT) |

systemd unit and sudo rule: `deploy/systemd/ap2cloud.service` + `ap2cloud.sudoers`.

~~~
sudo useradd -r -s /usr/sbin/nologin ap2cloud
sudo mkdir -p /opt/acepro2-cloud && sudo cp -r fake_cloud deploy/acme/deploy_cert.sh /opt/acepro2-cloud/server/
sudo cp fake_cloud/config.example.json /opt/acepro2-cloud/server/config.json   # then edit it
sudo cp deploy/systemd/ap2cloud.service /etc/systemd/system/
sudo cp deploy/systemd/ap2cloud.sudoers /etc/sudoers.d/ap2cloud-restart
sudo systemctl daemon-reload && sudo systemctl enable --now ap2cloud
~~~

Sanity check from any LAN host:

~~~
curl -sk --resolve service-cloud-test.insta360.com:443:192.168.1.251 \
     https://service-cloud-test.insta360.com/__status
~~~

## 5. Operating it

~~~
sudo systemctl status ap2cloud
curl -s http://127.0.0.1:8080/__status                       # per-media part progress
curl -s -X POST http://127.0.0.1:8080/__set -d '{"uploaded_list_mode":"finished"}'
curl -s 'http://127.0.0.1:8080/__reack?mediaId=sm-…&itemId=it-…&parts=1056'   # ask camera to resend parts
curl -s http://127.0.0.1:8080/__apply_skip                   # drop files that skip_ext now excludes
python3 server/test_fc.py server/fake_cloud.py               # HTTP-level regression, run after any change
python3 server/migrate_layout.py --config server/config.json # one-time: old per-media folders → Photo/Video/Live
~~~

**Triggering a backup:** the camera joins your Wi-Fi (the app pushed the credentials, or
command 112), then you flip "cloud backup" on in the camera/app - or run
`tools/ap2ctl.py toggle`. The camera asks for the pending parts; finished media are not resent.

**Camera stuck with "1 item left / cannot connect to server":** see pitfall 14 - check
`__status` for `reack` entries, and watch `logs/cloud.log` for the entrance/report cycle.

**Uninstall:** `router_teardown.sh`, `systemctl disable --now ap2cloud`, remove the unit and the
sudoers file, delete the acme.sh cron line and `~/.acme.sh`.
