# 03 · TLS and certificates: what it takes to impersonate the cloud

[← Overview](../../README.md) · [中文](../zh/03-tls-and-certificates.md) · Previous: [the 6666 channel](02-protocol.md) · Next: [the upload protocol](04-cloud-upload-protocol.md)

With the switch flipped (command 161), the only thing the camera needs from us is a server that
answers for its cloud hostname. This page is the story of getting there, in the order we lived it,
because every dead end is a trap you can fall into too.

## 1. Watch first: what the camera does on its own

Capturing on the router (`tcpdump -i br-lan host <camera>`) while the backup was switched on showed
a very small footprint:

* one DNS query, repeated until answered: `service-cloud-test.insta360.com` → a CNAME into a
  Chinese CDN (`*.w.cdngslb.com`) → TLS **1.3** to port 443 with that SNI;
* HTTP/1.1 inside (no ALPN in the ClientHello), connections closed after each request.

### Pitfall: ARP "monitoring mode" from a bridged laptop

Our first captures used an ARP man-in-the-middle script from the WSL2 box to mirror the camera's
traffic. The router's neighbour table ended up pointing the camera's IP at our laptop MAC, the
DNS replies were dropped there, and the camera saw *no answer at all* for minutes. We chased a
"camera does not resolve" bug that we had created. **Capture on the gateway, never poison the
gateway.**

## 2. DNS hijack on OpenWrt

One line in `/etc/dnsmasq.conf` (or `uci add_list dhcp.@dnsmasq[0].address=…`):

~~~
address=/service-cloud-test.insta360.com/192.168.1.251
~~~

followed by `/etc/init.d/dnsmasq restart`. The camera picked up the new answer within seconds.

* Pointed at a host that did not listen on 443: the camera sent a SYN every 2 s, ten times, gave
  up, and retried the whole cycle later. No fallback, no HTTP.
* Lesson: it is a plain HTTPS client with a short retry loop - nothing exotic.

## 3. Self-signed certificate: 56 failures

We ran `openssl s_server` on the router with a self-signed certificate whose CN was
`service-cloud-test.insta360.com` and whose SAN list included `*.insta360.com`. Result over three
minutes of toggling: **56 connections, all identical** - SYN, 472-byte ClientHello, our full
server flight, the camera ACKs and never sends Finished or an alert. Silent rejection.

That tells you the camera validates the chain against a trust store *and* does not tell you why.

### Reading the ClientHello

`tools/parse_clienthello.py capture.pcap` decodes it without Wireshark:

| Extension | Value | What it means |
|---|---|---|
| server_name | `service-cloud-test.insta360.com` | SNI is sent, so the client sets a hostname (hostname check is *armed*). |
| supported_versions | 0x0304, 0x0303 | TLS 1.3 and 1.2. |
| ALPN | absent | HTTP/1.1 only. |
| cipher suites | 1303, 1302, 1301, 1304, 1305, cca8, cca9, … | mbedTLS default order. |
| groups / signature_algorithms | x25519, secp256r1, secp384r1, … / ecdsa_secp256r1, rsa_pss, … | defaults again. |
| status_request, SCT | absent | no OCSP / CT checks. |

A stock mbedTLS client, in other words. The behaviour would be decided by how the firmware
configures it, which we could only learn from the firmware.

## 4. Ask the firmware (summary - details in 05)

* The trust store is `a:/cacert.pem` in the system ROMFS: 137 Mozilla roots (bundle dated
  2023-05-30). It is loaded at start-up with no hash or signature check.
* The generic TLS context factory sets `authmode = REQUIRED` **and** a custom verify callback.
  The callback clears exactly one flag: `MBEDTLS_X509_BADCERT_CN_MISMATCH` (0x04). Everything
  else - unknown CA, expired, wrong key usage - still fails.
* Therefore: **the hostname does not matter, the chain does.** Any certificate issued by a CA in
  the camera's bundle is accepted for any name.

## 5. The certificate we actually need

A free, publicly trusted certificate for a name we control. With the router behind double NAT
(port forwarding impossible) HTTP-01 was out; DNS-01 it is:

~~~
# on the NAS (or wherever the fake cloud runs)
curl https://get.acme.sh | sh -s email=you@example.com
~/.acme.sh/acme.sh --issue --dns dns_duckdns -d cam.example.duckdns.org --keylength ec-256
# deploy hook that writes the chain and restarts the service: deploy/acme/deploy_cert.sh
~/.acme.sh/acme.sh --install-cert -d cam.example.duckdns.org --ecc \
  --fullchain-file /opt/acepro2-cloud/server/certs/fullchain.pem \
  --key-file       /opt/acepro2-cloud/server/certs/key.pem \
  --reloadcmd      /opt/acepro2-cloud/server/deploy_cert.sh
~~~

Two details that cost us an hour each:

* `openssl s_server` loads **only the leaf** with `-cert`; the camera rejects an incomplete chain
  (the test client saw `verify error 20/21`). Always pass `-cert_chain fullchain.pem`.
* A one-shot `s_server -naccept 1` dies after the first connection; the camera reconnects every
  few seconds, so wrap it in a loop (see `deploy/router/openwrt/hijack_probe.sh` for the probe
  setup).

## 6. Success: what the camera says to "the cloud"

With the real chain in place the camera completed the handshake and sent plain HTTP/1.1 requests
that `tools/tls_probe_server.py` logged for us:

~~~
GET /cloud/service/camera/upload/config HTTP/1.1
Host: service-cloud-test.insta360.com
Accept: */*
Referer: https://cloud.insta360.com/
x-insta360-sdk-ver: 1.0.0
x-insta360-firmware-ver: v_2.0.5
x-insta360-camera-model: Insta360 Ace Pro 2
User-Agent: insta360/iac3
Authentication: <JWT, HS256, long expired>
Connection: Close
~~~

The JWT carries an openId, a keyVersion and an encrypted blob; the fake cloud does not validate it
(but can log it, so you can tell cameras apart). The endpoint list and the JSON shapes are in
[04-cloud-upload-protocol](04-cloud-upload-protocol.md).

## 7. Disclosure note

The CN-mismatch tolerance is a weakness in the firmware: whoever controls DNS on the camera's
network can read and sink its cloud traffic with any publicly trusted certificate. We publish it
because the project depends on it and because owners deserve to know; the mitigation is on the
vendor side (pin the hostname or the CA). Nothing here bypasses authentication on Insta360's
servers - we only talk to the camera.
