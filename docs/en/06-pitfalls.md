# 06 · Pitfalls (in the order we hit them)

[← Overview](../../README.md) · [中文](../zh/06-pitfalls.md) · Previous: [firmware analysis](05-firmware-analysis.md) · Next: [deployment](07-deployment.md)

Every item cost real time. Symptom → cause → what to do.

### Network observation

1. **Camera "never resolves" the cloud name after we started capturing.** We had ARP-spoofed the
   gateway from a bridged WSL2 host; the router's neighbour table pointed the camera's IP at
   the laptop and the DNS replies died there. → Capture on the gateway (`tcpdump -i br-lan`),
   never poison the gateway from inside the LAN.
2. **Hijacked DNS, camera sends SYN every 2 s and nothing else.** The target IP had no listener
   on 443. The camera retries ten times, then idles; it does not fall back to HTTP or another
   name. → Have the TLS listener up *before* you flip the DNS.
3. **`openssl s_server` client shows `verify error 20/21`.** `-cert` loads only the leaf. → add
   `-cert_chain fullchain.pem`.
4. **s_server exits after the first connection** (`-naccept 1`) and the camera's next attempt
   lands on a closed port. → run it in a loop (`hijack_probe.sh` does).
5. **56 connections, ClientHello answered, camera ACKs and leaves.** Self-signed certificate
   with the right CN and SANs: the firmware verifies the chain against its own bundle and only
   forgives hostname mismatches. → publicly trusted certificate, DNS-01 (03).
6. **`lsusb` empty on WSL2.** USB devices are not passed through; use `usbipd attach` or check
   the descriptor on Windows. (Not needed for the project - USB is mass storage only.)

### OpenWrt quirks

7. **Background process on the router is gone when the ssh session ends** (no `nohup` rescue
   with busybox `sh`). → keep the ssh session open from the host, or use `setsid` with stdin/
   stdout redirected to files.
8. **`timeout` does not exist and `sleep 0.5` is invalid** (busybox). → use `pidof`/`kill` and
   whole seconds.
9. **Alias IP and NAT rules vanish after a reboot** - they were ad-hoc `ip addr add` and
   `iptables` commands. → persist with uci (`network.ap2alias`) and an nft file in
   `/etc/nftables.d/` (07).

### The 6666 channel

10. **SET 161 answers 400 for `08 01`.** The value has to sit inside field 1: `0a 02 08 01`.
11. **The app "cannot connect" during a backup.** The camera does not service 6666 commands
    while uploading (handshake and keepalive still work). Wait, or toggle the switch off.

### The fake cloud

12. **Requests arrive, camera logs "Response error code", nothing else.** `code` must be a JSON
    **number** 0; `"0"` or a missing key is rejected by the cJSON type check (05).
13. **entrance answered, but the camera never connects to the PUT URL** - no DNS, no SYN. The url
    info lacked a `Content-MD5` header; the PUT builder aborts on a NULL md5 before opening a
    socket. → echo the `sign` from the entrance query as that header.
14. **One huge video finishes on the server, camera says "cannot connect to server" with 1 item
    pending forever.** We assembled 1056 parts inside the PUT request (2 min 10 s); the camera
    timed out after ~3 s and never got that part's response. → record the part, answer 200 at
    once, assemble in a background thread; and when the camera asks again, list the parts whose
    200 was never delivered as *uncompleted*, then just re-ack the re-upload (`reack`).
15. **A few PUTs arrive truncated** (11 of ~10,000). The camera detects the failed exchange and
    resends the same part ~1.6 s later, complete. → overwrite, do not reject.
16. **Every entrance returns 500 after a deploy.** A text replacement in `fake_cloud.py` was
    anchored on a non-unique line and overwrote the wrong handler. → anchor edits on the `def`
    line and run `test_fc.py` (an HTTP-level round trip) after every change.
17. **Files show a modification time 8 hours in the future.** The camera's `shootTime` is local
    wall-clock time encoded as UTC. → take the timestamp from the file name and convert in the
    server's time zone.
18. **Trying to save disk by refusing the low-resolution `.lrv` files stalls the item.** The
    camera needs an ETag for every part of every file. → accept and discard (`skip_ext`).
19. **`media/uploaded/list` returns empty.** Fine once; if the camera rescans the card it may
    offer finished media again. → `uploaded_list_mode = "finished"` answers with what is
    assembled.

### Firmware

20. **ET_REL ELF import gives 0 functions in Ghidra.** The image is a raw ThreadX blob.
    → `mkslice.py` (ET_EXEC with the exact base). Remember **VA = raw + 0x50000**; passing a
    VA as a raw offset produces "No procedure exists at the requested address".
21. **The "delete after upload" flag does nothing.** Written to `cloud_backup.json`, but the
    delete routine is a stub on 2.0.51. Manage the card yourself.
22. **Certificate renewal is easy to forget.** The first certificate was issued on the WSL box
    with no deploy hook. → run acme.sh on the server host with a `reloadcmd` that validates the
    chain (≥ 2 certificates, ≥ 30 days) and restarts the service.
